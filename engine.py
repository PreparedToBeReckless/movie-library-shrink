#!/usr/bin/env python3
"""Turn a dropped folder of movies into one cleaned file each.

The file lands in a Processed folder next to the dropped folder.
By default the picture is copied, the original audio stays, and a louder
stereo track is added in front and marked as the default.

With --compress the picture keeps its shape and fills a 1280x720 frame.
A smaller picture is scaled up until it touches that frame. 4:3 gets side
bars only. Wider than 16:9 gets bars on the top and bottom only.
The picture rate is the one that fills 2 GB in 1 hour 40 minutes, and
it stays at or below the source rate. Longer movies come out larger.
--1080 does the same fit on a 1920x1080 frame, at 4 GB in 1 hour 40 minutes.
Only the louder stereo track and the English soft subtitles are kept,
unless --keep-audio is set. Then the other audio tracks stay too.
Words go onto the picture only when the movie is not in English, or when
a subtitle track contains just the translated lines.
The folder is scanned first. A movie that is already done is moved into
Processed, even when --keep is set, so the dropped folder is left with
only the movies that still need work. Those are processed after that.
The original of a movie that was written is removed unless --keep is set.
Movies run one, two, or three at a time with --jobs. Each of those movies
keeps its own progress. The loudness pass finishes before the picture
work starts. A picture already near the target size is copied, even when
it is larger than 720p, because a new encode at almost the same rate looks
worse. A picture that is already a 1280x720 HEVC or H.264 frame at or
below the rate this app would write is copied too.

A file with a broken chapter mark, a subtitle the container cannot store,
or a loudness reading that will not parse is retried without that piece.
The original movie is left in place when a file still cannot be written.
Each run rewrites AudioBoost.log in the Processed folder.
ffmpeg, its codecs, and Python are stored inside the app.
A real shrink uses two-pass 10-bit x265 so dark areas and fine detail
keep their share of the bits. Hardware HEVC is the backup.
The louder track is resampled with Soxr when that resampler is present.
The 720p fit uses zimg when that scaler is present.
"""

import sys

sys.dont_write_bytecode = True

import hashlib
import json
import os
import re
import shutil
import sqlite3
import ssl
import stat
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

MIN_BYTES = int(os.environ.get("AUDIOBOOST_MIN_BYTES", str(100 * 1024 * 1024)))
TARGET_I = -16.0
TARGET_TP = -1.5
TARGET_LRA = 11.0
# Finder shows decimal gigabytes. 2 GB is the size of a 1 hour 40 minute movie.
# 1080p uses twice that size. The audio stays 256 kbps, so the picture rate
# comes out a little more than double.
TARGET_BYTES = int(os.environ.get("AUDIOBOOST_TARGET_BYTES", "2000000000"))
FRAME_W = 1280
FRAME_H = 720
AUDIO_BPS = 256_000
STANDARD_SECONDS = 100 * 60
# A new encode has to cut more than this or the second generation looks worse
# than the file it replaced. 1.35 is about 26% above the rate this app writes.
LEAVE_RATIO = 1.35
# Compress keeps only the boosted stereo track unless the window asks to keep the rest.
STRIP_AUDIO = True
SKIP_DIRS = {
    "processed",
    "incomplete",
    "transcode",
    "sample",
    "samples",
    "screens",
    "screenshots",
    "proof",
    "featurettes",
}
JUNK_WORDS = {
    "1080p", "720p", "2160p", "480p", "576p", "4k", "uhd", "hdr", "sdr", "dv",
    "bluray", "blu", "ray", "bdrip", "brrip", "bdremux", "remux", "webrip",
    "webdl", "web", "dl", "hdtv", "hdrip", "dvdrip", "dvd", "cam", "camrip",
    "telesync", "hdts", "hdtc", "hc", "ts", "scr", "screener", "retail",
    "x264", "x265", "h264", "h265", "hevc", "avc", "xvid", "divx",
    "10bit", "10bits", "8bit", "hi10p",
    "aac", "aac2", "aac5", "ac3", "eac3", "ddp", "ddp5", "dd", "dts", "truehd",
    "atmos", "ma", "flac",
    "yify", "yts", "rarbg", "amzn", "nf", "dsnp", "hmax", "atvp", "pcok",
    "multi", "dual", "dubbed", "subbed", "subs", "sub", "dksubs", "bsl",
    "extended", "unrated", "directors", "cut", "proper", "repack", "internal",
    "readnfo", "galaxy", "hq", "hd", "complete", "limited", "remastered",
    "criterion", "imax",
}
TRAILING_GROUPS = {
    "bone", "lama", "splice", "edith", "asiimov", "hallowed", "playhd", "rapta",
    "ethel", "byndr", "kyogo", "dks", "yify", "sparks", "geckos", "ntb", "fgg",
}
BAD_NAME = '\\/:*?"<>|'
PLEX_DB = Path.home() / "Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db"


_log_file = None
_io_lock = threading.Lock()
_job = threading.local()
_name_lock = threading.Lock()
_claimed = set()
_cache_lock = threading.Lock()
_cleanup_lock = threading.Lock()


def say(message):
    with _io_lock:
        print(message, flush=True)
        note = log_note(message)
        if note:
            _write_log(note)


def emit(message):
    """A progress line. The caller already decided whether it belongs in the log."""
    with _io_lock:
        print(message, flush=True)


def log_note(message):
    # Progress ticks stay on screen. The log keeps the steps and the result.
    if message.startswith(("FRAC ", "OVERALL ")):
        return None
    if message.startswith("PHASE ") and ("%" in message or "movies at once" in message):
        return None
    if message.startswith("PHASE "):
        return message[6:]
    if message.startswith("COUNT "):
        return f"Found {message[6:]} movies"
    if message.startswith("ITEM "):
        parts = message.split(" ", 3)
        if len(parts) == 4:
            return f"{parts[1]} of {parts[2]}  {parts[3]}"
    if message.startswith("NAME "):
        return f"Writing {message[5:]}"
    if message.startswith("LEVEL "):
        return f"Loudness {message[6:]}"
    if message.startswith("OK "):
        return f"Wrote {message[3:]}"
    if message.startswith("SKIP "):
        return message[5:]
    if message.startswith("MODE "):
        return None
    return message


def _write_log(message):
    # Caller holds _io_lock.
    if _log_file is None:
        return
    stamp = time.strftime("%H:%M:%S")
    text = str(message).splitlines() or [""]
    _log_file.write("".join(f"{stamp}  {line}\n" for line in text))
    _log_file.flush()


def log(message):
    with _io_lock:
        _write_log(message)


def show_phase(text, batch=None):
    """One step. Several movies each keep their own line."""
    if batch is not None and batch.slots > 1:
        log(text)
        source = getattr(_job, "source", None)
        if source is not None:
            batch.report(None, None, phase=text, source=source)
        return
    say(f"PHASE {text}")


def open_log(processed, root, compress):
    global _log_file
    try:
        handle = open(processed / "AudioBoost.log", "w", encoding="utf-8")
    except OSError:
        handle = None
    with _io_lock:
        _log_file = handle
    if handle is None:
        return
    log("AudioBoost Compress" if compress else "AudioBoost")
    log(time.strftime("%Y-%m-%d %H:%M"))
    log(f"Folder {root}")


def close_log():
    global _log_file
    with _io_lock:
        if _log_file is None:
            return
        _log_file.close()
        _log_file = None


def log_detail(err):
    lines = []
    for line in str(err or "").splitlines():
        text = " ".join(line.strip().split())
        if not text:
            continue
        lower = text.lower()
        if lower.startswith(("frame=", "size=", "progress=")):
            continue
        if "speed=" in lower and "bitrate=" in lower and "fps=" in lower:
            continue
        lines.append(text[:500])
    if not lines:
        return
    log("Detail:")
    for line in lines[-40:]:
        log(f"  {line}")


def tool(name):
    here = Path(__file__).resolve().parent
    # The app keeps ffmpeg and ffprobe beside this file. Homebrew is only a fallback.
    for path in (here / "bin" / name, here / "vendor" / "tools" / "bin" / name):
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        path = Path(folder) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return name


FFMPEG = tool("ffmpeg")
FFPROBE = tool("ffprobe")


def run(cmd, timeout):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )


def probe(path):
    proc = run(
        [
            FFPROBE, "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", "-show_chapters", str(path),
        ],
        timeout=180,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError((proc.stderr or "ffprobe failed").strip()[-400:])
    return json.loads(proc.stdout)


def duration_of(info):
    try:
        return float(info["format"].get("duration") or 0)
    except (TypeError, ValueError):
        return 0.0


def streams(info, kind):
    return [stream for stream in info.get("streams", []) if stream.get("codec_type") == kind]


def finite(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def chapters_ok(info):
    # A chapter that starts before the picture is common on some disc rips.
    # Copying it stretches the file or makes the muxer reject the header.
    for chapter in info.get("chapters") or []:
        start = finite(chapter.get("start_time"))
        end = finite(chapter.get("end_time"))
        if start is None or start < 0:
            return False
        if end is not None and (end < 0 or end < start):
            return False
    return True


def file_timeout(path):
    gigabytes = max(1.0, path.stat().st_size / 1e9)
    return int(max(1800, gigabytes * 900))


def is_open(path):
    proc = subprocess.run(
        ["lsof", "--", str(path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0


def videos_here(folder):
    found = []
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        if name.startswith(".") or name.startswith("._"):
            continue
        path = folder / name
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".mkv", ".mp4", ".m4v"}:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size >= MIN_BYTES:
            found.append(path)
    sources = [path for path in found if "audioboost" not in path.name.lower()]
    # The name AudioBoost only means the loud track was added. The picture
    # may still be the original. A later probe decides whether to compress it.
    # When the original is still beside that file, read the original.
    return sources or found


def scan(root):
    movies = []
    seen = set()
    for path in videos_here(root):
        movies.append(path)
        seen.add(path)
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [
            name
            for name in dirnames
            if name.lower() not in SKIP_DIRS and not name.startswith(".")
        ]
        folder = Path(dirpath)
        if folder == root:
            continue
        for path in videos_here(folder):
            if path not in seen:
                movies.append(path)
                seen.add(path)
    # One file per folder: the largest video. Smaller copies are junk.
    best = {}
    loose = []
    for path in movies:
        if path.parent == root:
            loose.append(path)
            continue
        current = best.get(path.parent)
        if current is None or path.stat().st_size > current.stat().st_size:
            best[path.parent] = path
    chosen = loose + list(best.values())
    chosen.sort(key=lambda item: str(item).lower())
    return chosen


def looks_dirty(title):
    lowered = title.lower()
    markers = ("www", "uindex", "1080", "720p", "2160", "yts", "bluray", "webrip", "x264", "x265", ".org")
    return any(marker in lowered for marker in markers)


def plex_title(path):
    if not PLEX_DB.is_file():
        return None, None
    try:
        uri = f"file:{PLEX_DB}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return None, None
    try:
        row = conn.execute(
            """
            SELECT mi.title, mi.year
            FROM media_parts mp
            JOIN media_items m ON m.id = mp.media_item_id
            JOIN metadata_items mi ON mi.id = m.metadata_item_id
            WHERE mp.file = ?
            LIMIT 1
            """,
            (str(path),),
        ).fetchone()
    except sqlite3.Error:
        return None, None
    finally:
        conn.close()
    if not row:
        return None, None
    title, year = row[0] or "", row[1]
    if looks_dirty(title):
        title = ""
    year = year if isinstance(year, int) and year > 1900 else None
    return title.strip() or None, year


def parse_release_name(raw):
    text = raw
    text = re.sub(r"www\.[^\s\]]+\s*[-–—]+\s*", " ", text, flags=re.I)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"\((?!\d{4}\))[^)]*\)", " ", text)
    year = None
    year_match = re.search(r"\b(?:19|20)\d{2}\b", text)
    if year_match:
        year = int(year_match.group(0))
        text = text[: year_match.start()] + " " + text[year_match.end() :]
    text = text.replace(".", " ").replace("_", " ").replace("-", " ")
    text = re.sub(r"\b(?:ddp|dd|eac3|ac3|aac)\s*\d?\s*[\.\s]?\s*[0-8]\s*[\.\s]?\s*1\b", " ", text, flags=re.I)
    text = re.sub(r"\b[257][\.\s]?1\b", " ", text)
    text = re.sub(r"\b(?:aac|ddp)\s*2[\.\s]?0\b", " ", text, flags=re.I)
    text = re.sub(r"\b[hx]\s*\.?\s*26[45]\b", " ", text, flags=re.I)
    text = re.sub(r"\b10\s*bits?\b", " ", text, flags=re.I)
    words = []
    for word in text.split():
        token = word.strip(" .,-_()[]{}")
        if not token:
            continue
        key = token.lower()
        if key in JUNK_WORDS or key in TRAILING_GROUPS:
            continue
        if re.fullmatch(r"\d{3,4}p", key):
            continue
        if key in {"264", "265", "h", "x"}:
            continue
        words.append(token)
    while words and words[-1].lower() in TRAILING_GROUPS:
        words.pop()
    title = re.sub(r"\s+", " ", " ".join(words)).strip(" .-")
    return title, year


def sanitize(name):
    cleaned = "".join(" " if char in BAD_NAME else char for char in name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .-")
    return cleaned[:180].strip(" .-")


IMDB_CACHE_PATH = Path.home() / "Library/Caches/AudioBoost/imdb.json"
_imdb_memory = {}
_imdb_lock = threading.Lock()


def name_tokens(text):
    stop = {"the", "a", "an", "of", "and", "in", "on", "to", "for", "part"}
    return [word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in stop and len(word) > 1]


def imdb_confident(query, year, item):
    name = item.get("l") or ""
    kind = (item.get("q") or "").lower()
    if kind in {"tv series", "podcast series", "podcast", "video game", "videogame", "music video"}:
        return False
    item_year = item.get("y")
    if isinstance(item_year, int) and year and abs(item_year - year) > 1:
        return False
    query_words = name_tokens(query)
    result_words = set(name_tokens(name))
    if not query_words or not result_words:
        return False
    if len(query_words) == 1:
        return query_words[0] in result_words
    return all(word in result_words for word in query_words)


def load_imdb_cache():
    if _imdb_memory:
        return
    try:
        saved = json.loads(IMDB_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if isinstance(saved, dict):
        _imdb_memory.update(saved)


def save_imdb_cache():
    try:
        IMDB_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        IMDB_CACHE_PATH.write_text(json.dumps(_imdb_memory), encoding="utf-8")
    except OSError:
        return


def imdb_lookup(title, year):
    with _imdb_lock:
        load_imdb_cache()
        key = f"{title}|{year or ''}".lower()
        if key in _imdb_memory:
            cached = _imdb_memory[key]
            return cached.get("title"), cached.get("year")
        query = f"{title} {year}" if year else title
        url = "https://v3.sg.media-imdb.com/suggestion/x/" + urllib.parse.quote(query) + ".json"
        request = urllib.request.Request(url, headers={"User-Agent": "AudioBoost"})
        context = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
        try:
            with urllib.request.urlopen(request, timeout=5, context=context) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
        except (OSError, json.JSONDecodeError, TimeoutError):
            return None, None
        chosen = None
        for item in payload.get("d") or []:
            if imdb_confident(title, year, item):
                chosen = item
                break
        if not chosen:
            _imdb_memory[key] = {"title": None, "year": None}
            save_imdb_cache()
            return None, None
        found_year = chosen.get("y") if isinstance(chosen.get("y"), int) and chosen.get("y") > 1900 else None
        _imdb_memory[key] = {"title": chosen.get("l"), "year": found_year}
        save_imdb_cache()
        return chosen.get("l"), found_year


def titled_output(title, year):
    title = sanitize(title)
    if year:
        return f"{title} {year} AudioBoost.mkv"
    return f"{title} AudioBoost.mkv"


def original_output_name(path):
    stem = path.stem
    if stem.lower().endswith(" audioboost"):
        stem = stem[: -len(" audioboost")].rstrip()
    stem = sanitize(stem) or "Untitled"
    return f"{stem} AudioBoost.mkv"


def movie_name(path, root):
    source = path.parent.name if path.parent != root else path.stem
    parsed_title, parsed_year = parse_release_name(source)
    if not parsed_title:
        parsed_title, parsed_year = parse_release_name(path.stem)
    plex_name, plex_year = plex_title(path)
    if plex_name:
        return titled_output(plex_name, parsed_year or plex_year)
    if parsed_title:
        imdb_name, imdb_year = imdb_lookup(parsed_title, parsed_year)
        if imdb_name:
            return titled_output(imdb_name, imdb_year or parsed_year)
    return original_output_name(path)


def release_claim(path):
    if path is None:
        return
    with _name_lock:
        _claimed.discard(str(path))


def _reserve_name(path):
    # Caller holds _name_lock. A new name is held until this movie finishes.
    key = str(path)
    if key in _claimed or path.exists():
        return False
    _claimed.add(key)
    return True


def _same_movie(path, source_duration, match):
    # Caller holds _name_lock. A file still being written is not a finished movie.
    if not path.exists() or str(path) in _claimed:
        return False
    if match is not None:
        return match(path, source_duration)
    try:
        existing = duration_of(probe(path))
    except RuntimeError:
        return False
    if not source_duration or existing <= 0:
        return False
    return abs(existing - source_duration) <= max(5.0, source_duration * 0.02)


def unique_destination(processed, filename, source_duration, match=None):
    with _name_lock:
        candidate = processed / filename
        if _reserve_name(candidate):
            return candidate
        if _same_movie(candidate, source_duration, match):
            return candidate
        stem = candidate.stem
        number = 2
        while True:
            alt = processed / f"{stem} {number}.mkv"
            if _reserve_name(alt):
                return alt
            # Numbered names are reused only for the compressed match.
            if match is not None and _same_movie(alt, source_duration, match):
                return alt
            number += 1


def downmix_prefix(channels):
    if channels <= 1:
        return "pan=stereo|c0=c0|c1=c0,"
    if channels == 2:
        return ""
    if channels == 6:
        # FL FR FC LFE BL BR. Center (dialog) is weighted above the other channels.
        return "pan=stereo|c0=0.35*c0+0.45*c2+0.20*c4|c1=0.35*c1+0.45*c2+0.20*c5,"
    return "aformat=channel_layouts=stereo,"


def human_time(seconds):
    seconds = int(max(0, round(seconds)))
    if seconds < 60:
        return f"{seconds} sec"
    minutes = seconds // 60
    if minutes < 90:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if minutes == 0:
        return f"{hours} hr"
    return f"{hours} hr {minutes} min"


class Batch:
    def __init__(self, movies, slots=1):
        self.total = len(movies)
        self.slots = max(1, slots)
        self.index = 0
        self.finished = 0
        self.total_bytes = 0
        for movie in movies:
            try:
                self.total_bytes += movie.stat().st_size
            except OSError:
                pass
        self.done_bytes = 0
        self.started = time.time()
        self.lock = threading.Lock()
        self.live = {}

    def begin(self, index):
        with self.lock:
            self.index = index
            self._emit()

    def bind(self, source, name, file_size):
        with self.lock:
            key = str(source)
            index = self._take_slot(key)
            slot = self.live.setdefault(key, {})
            slot["name"] = " ".join(str(name).split()) or "Movie"
            slot["size"] = file_size
            slot["index"] = index
            slot.setdefault("frac", 0.0)
            slot.setdefault("phase", "Starting")
            if self.slots > 1:
                self._emit()

    def finish(self, file_size, source=None):
        with self.lock:
            if source is not None:
                slot = self.live.get(str(source))
                if slot is not None:
                    slot["done"] = True
                    slot["frac"] = 1.0
                    slot["phase"] = "Done"
                    slot["bytes"] = file_size
            self.done_bytes += file_size
            self.finished += 1
            self._emit()

    def report(self, current_bytes, pass_left, phase=None, source=None, file_frac=None):
        with self.lock:
            if source is not None:
                key = str(source)
                slot = self.live.setdefault(key, {})
                if slot.get("done"):
                    return
                if "index" not in slot:
                    slot["index"] = self._take_slot(key)
                if current_bytes is not None:
                    slot["bytes"] = current_bytes
                if file_frac is not None:
                    slot["frac"] = max(0.0, min(1.0, file_frac))
                if pass_left is not None:
                    slot["left"] = pass_left
                if phase:
                    slot["phase"] = " ".join(str(phase).split())
                    if "%" not in slot["phase"]:
                        slot.pop("left", None)
            self._emit()

    def drop(self, source):
        with self.lock:
            key = str(source)
            slot = self.live.get(key)
            if slot is None or slot.get("done"):
                return
            self.live.pop(key, None)
            if self.slots > 1 and "index" in slot:
                emit(f"BAR {int(slot['index']) + 1} hide")
            self._emit()

    def _take_slot(self, key):
        # Caller holds self.lock. A finished row gives its place to the next movie.
        current = self.live.get(key)
        if current is not None and not current.get("done") and "index" in current:
            return current["index"]
        busy = set()
        for other, slot in self.live.items():
            if other == key or slot.get("done"):
                continue
            if "index" in slot:
                busy.add(slot["index"])
        for number in range(self.slots):
            if number in busy:
                continue
            for other, slot in list(self.live.items()):
                if other != key and slot.get("done") and slot.get("index") == number:
                    self.live.pop(other, None)
            return number
        return 0

    def _active_bytes(self):
        return sum(slot.get("bytes") or 0 for slot in self.live.values() if not slot.get("done"))

    def _emit(self):
        # Caller holds self.lock.
        if self.slots > 1:
            self._emit_bars()
            return
        processed = self.done_bytes + self._active_bytes()
        overall = 0.0 if self.total_bytes <= 0 else min(1.0, processed / self.total_bytes)
        running = [slot for slot in self.live.values() if not slot.get("done")]
        phase = None
        left = None
        if len(running) == 1:
            phase = running[0].get("phase")
            left = running[0].get("left")
        if phase:
            emit(f"PHASE {phase}")
        emit(f"FRAC {overall:.3f}")
        prefix = f"{self.index} of {self.total}"
        elapsed = time.time() - self.started
        if elapsed < 12 or processed < 8_000_000:
            emit(f"OVERALL {prefix} · estimating time")
            return
        rate = processed / elapsed if elapsed else 0
        remaining = max(0, self.total_bytes - processed) / rate if rate else 0
        extra = f" · this pass {human_time(left)}" if left else ""
        emit(f"OVERALL {prefix} · about {human_time(remaining)} left{extra}")

    def _emit_bars(self):
        # One line per movie. The time on that line is that movie's encode, not the whole folder.
        rows = sorted(self.live.values(), key=lambda slot: slot.get("index", 0))
        for slot in rows:
            index = int(slot.get("index", 0)) + 1
            frac = 1.0 if slot.get("done") else float(slot.get("frac") or 0)
            name = slot.get("name") or "Movie"
            phase = slot.get("phase") or "Starting"
            emit(f"BAR {index} {frac:.3f} {name} · {phase}")
        running = sum(1 for slot in self.live.values() if not slot.get("done"))
        prefix = f"{self.finished} of {self.total} finished"
        if running:
            prefix += f" · {running} running"
        emit(f"OVERALL {prefix}")


def ffmpeg_job(cmd, timeout, duration, phase, start_weight, end_weight, batch=None, file_size=0):
    source = getattr(_job, "source", None)

    def publish(text, file_frac, pass_left, remember=True):
        if remember and "%" not in text:
            log(text)
        if batch is None:
            say(f"PHASE {text}")
            say(f"FRAC {file_frac:.3f}")
            return
        batch.report(
            file_size * file_frac, pass_left, phase=text, source=source, file_frac=file_frac,
        )

    publish(phase, start_weight, None)
    command = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    errors = []

    def collect_errors():
        errors.append(proc.stderr.read() if proc.stderr is not None else "")

    # Loudnorm prints its reading as the process exits. Wait for that read.
    errors_thread = threading.Thread(target=collect_errors, daemon=True)
    errors_thread.start()
    started = time.time()
    last_report = 0.0
    block = {}
    assert proc.stdout is not None
    for raw in proc.stdout:
        if time.time() - started > timeout:
            proc.kill()
            proc.wait(timeout=10)
            errors_thread.join(timeout=2)
            raise RuntimeError(f"{phase} timed out")
        line = raw.strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        block[key] = value
        if key != "progress":
            continue
        finished = value == "end"
        clock = block.get("out_time", "")
        speed = None
        speed_text = block.get("speed", "")
        if speed_text.endswith("x"):
            speed = finite(speed_text[:-1])
        position = None
        if clock.count(":") == 2:
            hours, minutes, seconds = clock.split(":")
            position = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        block = {}
        if position is None:
            continue
        elapsed = max(0.1, time.time() - started)
        if not speed or speed < 0.05:
            speed = position / elapsed if position > 1 else None
        pass_frac = 1.0 if duration <= 0 else min(1.0, position / duration)
        remaining_media = max(0.0, duration - position)
        pass_left = (remaining_media / speed) if speed else None
        file_frac = start_weight + (end_weight - start_weight) * pass_frac
        now = time.time()
        if now - last_report < 0.5 and not finished:
            continue
        last_report = now
        percent = int(pass_frac * 100)
        if pass_left is None:
            publish(f"{phase} {percent}%", file_frac, pass_left, remember=False)
        else:
            rate = f"{speed:.1f}x · " if speed else ""
            publish(
                f"{phase} {percent}% · {rate}{human_time(pass_left)} left",
                file_frac,
                pass_left,
                remember=False,
            )
    code = proc.wait(timeout=30)
    errors_thread.join(timeout=5)
    err = errors[0] if errors else ""
    if code == 0 and batch is not None:
        # Keep the last percent line on screen. Only the filled amount moves.
        batch.report(file_size * end_weight, None, source=source, file_frac=end_weight)
    elif code == 0:
        say(f"FRAC {end_weight:.3f}")
    return code, err


def measure(path, stream_index, channels, timeout, duration, batch=None, file_size=0, codec="", weight_end=0.35):
    # AudioToolbox is Apple's media engine on the M4. It decodes AAC; other
    # codecs stay on ffmpeg's own decoders.
    decoder_options = [["-c:a", "aac_at"], []] if codec == "aac" else [[]]
    prefix = downmix_prefix(channels)
    err = ""

    def read(decoder, audio_filter):
        return ffmpeg_job(
            [FFMPEG, "-hide_banner", *decoder, "-i", str(path), "-map", f"0:{stream_index}", "-af", audio_filter, "-f", "null", "-"],
            timeout,
            duration,
            "Measuring loudness",
            0.0,
            weight_end,
            batch,
            file_size,
        )

    for decoder in decoder_options:
        _, err = read(decoder, f"{prefix}loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json")
        if '"input_i"' in err:
            break
    if '"input_i"' not in err and channels >= 6:
        prefix = "aformat=channel_layouts=stereo,"
        for decoder in decoder_options:
            _, err = read(decoder, f"{prefix}loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json")
            if '"input_i"' in err:
                break
    data = parse_loudnorm(err)
    if data is None:
        raise RuntimeError("no loudness reading")
    data["_prefix"] = prefix
    return data


def parse_loudnorm(err):
    # The reading is one flat JSON object. Other braces in the log are ignored.
    marker = (err or "").rfind('"input_i"')
    if marker < 0:
        return None
    start = err.rfind("{", 0, marker)
    end = err.find("}", marker)
    if start < 0 or end < 0:
        return None
    try:
        data = json.loads(err[start : end + 1])
    except json.JSONDecodeError:
        return None
    if finite(data.get("input_i")) is None:
        return None
    return data


def linear_ok(reading):
    integrated = finite(reading["input_i"])
    peak = finite(reading["input_tp"])
    offset = finite(reading["target_offset"]) or 0.0
    if integrated is None or peak is None:
        return False
    gain = (TARGET_I - integrated) + offset
    return (peak + gain) <= TARGET_TP


_RESAMPLE = None


def resample_filter():
    """48 kHz for the boosted track. Soxr is sharper when the source is not already 48 kHz."""
    global _RESAMPLE
    if _RESAMPLE is not None:
        return _RESAMPLE
    with _cache_lock:
        if _RESAMPLE is not None:
            return _RESAMPLE
        proc = run([FFMPEG, "-hide_banner", "-h", "filter=aresample"], timeout=30)
        text = ((proc.stdout or "") + (proc.stderr or "")).lower()
        if "soxr" in text:
            _RESAMPLE = "aresample=48000:resampler=soxr:precision=28:cheby=1"
        else:
            _RESAMPLE = "aresample=48000"
        return _RESAMPLE


def boost_filter(reading):
    prefix = reading.get("_prefix") or ""
    resample = resample_filter()
    # A file whose loudness numbers are missing still gets the same target.
    if reading.get("_plain"):
        return f"{prefix}loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA},{resample}"
    linear = "true" if linear_ok(reading) else "false"
    loudnorm = (
        f"loudnorm=I={TARGET_I}:TP={TARGET_TP}:LRA={TARGET_LRA}:"
        f"measured_I={reading['input_i']}:"
        f"measured_TP={reading['input_tp']}:"
        f"measured_LRA={reading['input_lra']}:"
        f"measured_thresh={reading['input_thresh']}:"
        f"offset={reading['target_offset']}:"
        f"linear={linear},{resample}"
    )
    return prefix + loudnorm


def existing_boost(info):
    """The stereo track this app already wrote. None when the movie still needs one."""
    found = []
    for stream in streams(info, "audio"):
        tags = stream.get("tags") or {}
        # MKV stores the label as title. MP4 stores it as name. Either key may be upper case.
        label = " ".join(
            str(value)
            for key, value in tags.items()
            if str(key).lower() in {"title", "name"} and value
        ).lower()
        if "audioboost" in label:
            found.append(stream)
    if not found:
        return None
    for stream in found:
        if (stream.get("disposition") or {}).get("default") == 1:
            return stream
    return found[0]


def language_of(stream):
    tags = stream.get("tags") or {}
    language = (tags.get("language") or stream.get("tags", {}).get("language") or "").lower()
    if re.fullmatch(r"[a-z]{2,3}", language) and language != "und":
        return language
    return None


SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt"}
SUB_LANGS = {
    "en": "eng", "eng": "eng", "english": "eng",
    "fr": "fra", "fre": "fra", "fra": "fra", "french": "fra",
    "es": "spa", "spa": "spa", "spanish": "spa",
    "de": "deu", "ger": "deu", "deu": "deu", "german": "deu",
    "it": "ita", "ita": "ita", "italian": "ita",
    "pt": "por", "por": "por", "portuguese": "por",
    "nl": "nld", "dut": "nld", "nld": "nld", "dutch": "nld",
    "pl": "pol", "pol": "pol", "polish": "pol",
    "ru": "rus", "rus": "rus", "russian": "rus",
    "ja": "jpn", "jpn": "jpn", "japanese": "jpn",
    "zh": "zho", "chi": "zho", "zho": "zho", "chinese": "zho",
    "ko": "kor", "kor": "kor", "korean": "kor",
    "sv": "swe", "swe": "swe", "swedish": "swe",
    "da": "dan", "dan": "dan", "danish": "dan",
    "no": "nor", "nor": "nor", "norwegian": "nor",
    "fi": "fin", "fin": "fin", "finnish": "fin",
    "ar": "ara", "ara": "ara", "arabic": "ara",
}


def subtitle_label(path):
    tokens = re.split(r"[.\s_\-]+", path.stem)
    language = None
    title = []
    for token in tokens:
        key = token.lower()
        if language is None and key in SUB_LANGS:
            language = SUB_LANGS[key]
            continue
        if key in {"hi", "sdh", "cc"}:
            title.append("SDH" if key == "sdh" else key.upper())
            continue
        title.append(token)
    return language, " ".join(title).strip() or None


FOREIGN_SUB_WORDS = {word for word, code in SUB_LANGS.items() if code != "eng"}
FOREIGN_SUB_CODES = {code for code in SUB_LANGS.values() if code != "eng"}


def english_text(value):
    tokens = set(re.findall(r"[a-z0-9]+", (value or "").lower()))
    if "english" in tokens or "eng" in tokens:
        return True
    if tokens & FOREIGN_SUB_WORDS or tokens & FOREIGN_SUB_CODES:
        return False
    return None


def english_sub_stream(stream):
    lang = language_of(stream)
    if lang in {"en", "eng"}:
        return True
    if lang:
        return False
    titled = english_text((stream.get("tags") or {}).get("title"))
    if titled is not None:
        return titled
    # An unlabeled track on an English release is the selectable English sub.
    return True


def english_sidecar(path):
    language, _title = subtitle_label(path)
    if language == "eng":
        return True
    if language:
        return False
    return True


BITMAP_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}


def word_set(value):
    return set(re.findall(r"[a-z0-9]+", (value or "").lower()))


def stream_words(stream):
    return word_set((stream.get("tags") or {}).get("title"))


def path_words(path):
    return word_set(Path(path).stem)


def is_sdh_words(words):
    return bool(words & {"sdh", "hi", "cc"})


def file_is_forced(path):
    # The file name also contains the movie title, so only an explicit role counts.
    words = path_words(path)
    if "forced" in words:
        return True
    return "foreign" in words and bool(words & {"parts", "only", "dialogue", "dialog"})


def stream_is_forced(stream):
    if (stream.get("disposition") or {}).get("forced") == 1:
        return True
    words = stream_words(stream)
    if words & {"forced", "signs", "songs", "narrative"}:
        return True
    return "foreign" in words and bool(words & {"parts", "only", "dialogue", "dialog", "audio"})


def stream_is_sdh(stream):
    if (stream.get("disposition") or {}).get("hearing_impaired") == 1:
        return True
    return is_sdh_words(stream_words(stream))


def positively_english_stream(stream):
    lang = language_of(stream)
    if lang in {"en", "eng"}:
        return True
    if lang:
        return False
    return english_text((stream.get("tags") or {}).get("title")) is True


def positively_english_file(path):
    language, _title = subtitle_label(path)
    return language == "eng"


def spoken_english(stream):
    # No language tag stays treated as English. A real tag decides.
    lang = language_of(stream)
    if lang in {"en", "eng"}:
        return True
    if lang:
        return False
    return True


def translation_target(subs, paths, primary):
    """One subtitle that may be drawn on the picture, or None.

    English audio never gets a full dialogue track drawn on. A forced track
    is the translated lines only. Another language gets one English
    translation, and only a track that says it is English.
    """
    usable = []
    for stream in subs:
        if "commentary" in stream_words(stream) or not english_sub_stream(stream):
            continue
        usable.append(stream)
    files = []
    for path in paths:
        if "commentary" in path_words(path) or not english_sidecar(path):
            continue
        files.append(path)
    if spoken_english(primary):
        for stream in usable:
            if stream_is_forced(stream) and not stream_is_sdh(stream):
                if positively_english_stream(stream) or language_of(stream) is None:
                    return {"reason": "forced", "stream": stream, "path": None}
        for path in files:
            if file_is_forced(path) and not is_sdh_words(path_words(path)):
                language, _title = subtitle_label(path)
                if positively_english_file(path) or language is None:
                    return {"reason": "forced", "stream": None, "path": path}
        return None
    ordered = [
        stream for stream in usable
        if positively_english_stream(stream) and not stream_is_forced(stream) and not stream_is_sdh(stream)
    ]
    ordered += [
        stream for stream in usable
        if positively_english_stream(stream) and not stream_is_forced(stream)
    ]
    if ordered:
        return {"reason": "foreign", "stream": ordered[0], "path": None}
    plain = [
        path for path in files
        if positively_english_file(path) and not file_is_forced(path) and not is_sdh_words(path_words(path))
    ]
    plain += [
        path for path in files
        if positively_english_file(path) and not file_is_forced(path)
    ]
    plain += [path for path in files if positively_english_file(path)]
    if plain:
        return {"reason": "foreign", "stream": None, "path": plain[0]}
    labeled = [stream for stream in usable if positively_english_stream(stream)]
    if labeled:
        return {"reason": "foreign", "stream": labeled[0], "path": None}
    return None


def same_subtitle(target, stream=None, path=None):
    if not target:
        return False
    if stream is not None and target.get("stream") is stream:
        return True
    return path is not None and target.get("path") is not None and Path(path) == Path(target["path"])


def subtitle_dispositions(subs, paths, primary, burned):
    # Drawn words stay out of the player list so they cannot appear twice.
    target = None if burned else translation_target(subs, paths, primary)
    roles = []
    for stream in subs:
        roles.append(playback_role(target, stream=stream))
    for path in paths:
        roles.append(playback_role(target, path=path))
    return roles


def playback_role(target, stream=None, path=None):
    if not same_subtitle(target, stream=stream, path=path):
        return "0"
    if target["reason"] == "forced":
        return "forced"
    return "default"


_TEXT_BURN = None


def text_burn_available():
    global _TEXT_BURN
    if _TEXT_BURN is not None:
        return _TEXT_BURN
    with _cache_lock:
        if _TEXT_BURN is None:
            proc = run([FFMPEG, "-hide_banner", "-filters"], timeout=30)
            tokens = set(((proc.stdout or "") + (proc.stderr or "")).split())
            _TEXT_BURN = "subtitles" in tokens
        return _TEXT_BURN


def subtitle_burn_filter(path):
    safe = str(path).replace("\\", "/").replace(":", "\\:")
    style = "Fontname=Helvetica\\,Fontsize=18\\,Outline=1"
    return f"subtitles=filename='{safe}':charenc=UTF-8:force_style='{style}'"


def write_burn_srt(source, target, dest):
    dest.unlink(missing_ok=True)
    stream = target.get("stream")
    if stream is not None:
        if (stream.get("codec_name") or "").lower() in BITMAP_SUBS:
            return False
        command = [
            FFMPEG, "-y", "-hide_banner", "-i", str(source),
            "-map", f"0:{stream['index']}", "-c:s", "srt", str(dest),
        ]
    else:
        command = [FFMPEG, "-y", "-hide_banner", "-i", str(target["path"]), "-c:s", "srt", str(dest)]
    proc = run(command, timeout=180)
    if proc.returncode != 0 or not dest.is_file():
        dest.unlink(missing_ok=True)
        return False
    try:
        body = dest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        dest.unlink(missing_ok=True)
        return False
    if "-->" not in body:
        dest.unlink(missing_ok=True)
        return False
    return True


def omit_burned_subtitle(subs, paths, target):
    if not target:
        return subs, paths
    if target.get("stream") is not None:
        subs = [stream for stream in subs if stream is not target["stream"]]
    if target.get("path") is not None:
        paths = [path for path in paths if Path(path) != Path(target["path"])]
    return subs, paths


def subtitle_codec_name(codec):
    # mov_text is what mp4 files use. Matroska cannot store it, so it becomes srt.
    if (codec or "").lower() in {"mov_text", "tx3g", "text", "webvtt"}:
        return "srt"
    return "copy"


def subtitle_codec_args(subs, external_subs):
    args = []
    for index, stream in enumerate(subs):
        args += [f"-c:s:{index}", subtitle_codec_name(stream.get("codec_name"))]
    for offset, path in enumerate(external_subs):
        codec = "srt" if path.suffix.lower() == ".vtt" else "copy"
        args += [f"-c:s:{len(subs) + offset}", codec]
    return args


def collect_sidecars(folder):
    found = []
    if not folder.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [
            name for name in dirnames
            if not name.startswith(".") and name.lower() not in {"sample", "samples", "screens", "screenshots", "proof"}
        ]
        for name in filenames:
            if name.startswith("._"):
                continue
            path = Path(dirpath) / name
            if path.suffix.lower() in SUB_EXTS:
                found.append(path)
    found.sort(key=lambda item: str(item).lower())
    return found[:12]


def subtitle_files(folder, source, root):
    found = collect_sidecars(folder)
    if folder != root:
        return found
    # A folder of loose movies should not pick up another movie's subtitles.
    other_videos = [video for video in videos_here(root) if video != source]
    if other_videos:
        stem = source.stem.lower()
        found = [path for path in found if stem in path.name.lower()]
    return found


def container_args(info, chapters, metadata):
    cmd = ["-max_muxing_queue_size", "1024"]
    if metadata:
        cmd += ["-map_metadata", "0"]
    # Broken chapter timestamps are left out even when a retry still asks for them.
    keep = bool(chapters) and chapters_ok(info)
    cmd += ["-map_chapters", "0" if keep else "-1"]
    return cmd


def build_command(
    source, info, reading, destination, external_subs, include_internal_subs,
    encoder="aac_at", decode_apple=False, chapters=True, metadata=True, main_video_only=False,
):
    audios = streams(info, "audio")
    videos = [main_video(info)] if main_video_only else streams(info, "video")
    subs = streams(info, "subtitle") if include_internal_subs else []
    primary = next((stream for stream in audios if (stream.get("disposition") or {}).get("default") == 1), audios[0])
    cmd = [FFMPEG, "-y", "-hide_banner", "-nostats"]
    if decode_apple:
        cmd += ["-c:a", "aac_at"]
    cmd += ["-i", str(source)]
    for sub in external_subs:
        cmd += ["-i", str(sub)]
    cmd += ["-filter_complex", f"[0:{primary['index']}]{boost_filter(reading)}[boost]"]
    for stream in videos:
        cmd += ["-map", f"0:{stream['index']}"]
    cmd += ["-map", "[boost]"]
    for stream in audios:
        cmd += ["-map", f"0:{stream['index']}"]
    for stream in subs:
        cmd += ["-map", f"0:{stream['index']}"]
    for index in range(len(external_subs)):
        cmd += ["-map", f"{index + 1}:0"]
    cmd += container_args(info, chapters, metadata)
    # The picture is copied, so words are never drawn on. A translation can still start on.
    for index, role in enumerate(subtitle_dispositions(subs, external_subs, primary, burned=False)):
        cmd += [f"-disposition:s:{index}", role]
    for offset, subpath in enumerate(external_subs):
        language, title = subtitle_label(subpath)
        stream_index = len(subs) + offset
        if language:
            cmd += [f"-metadata:s:s:{stream_index}", f"language={language}"]
        if title:
            cmd += [f"-metadata:s:s:{stream_index}", f"title={title}"]
    cmd += ["-c", "copy", "-c:a:0", encoder, "-b:a:0", "256k", "-ac:a:0", "2"]
    cmd += subtitle_codec_args(subs, external_subs)
    cmd += ["-metadata:s:a:0", "title=AudioBoost Stereo", "-disposition:a:0", "default"]
    primary_language = language_of(primary)
    if primary_language:
        cmd += ["-metadata:s:a:0", f"language={primary_language}"]
    for index, stream in enumerate(audios, start=1):
        cmd += [f"-disposition:a:{index}", "0"]
        title = (stream.get("tags") or {}).get("title")
        language = language_of(stream)
        if title:
            cmd += [f"-metadata:s:a:{index}", f"title={title}"]
        if language:
            cmd += [f"-metadata:s:a:{index}", f"language={language}"]
    cmd.append(str(destination))
    return cmd


def is_hdr(stream):
    transfer = (stream.get("color_transfer") or "").lower()
    return transfer in {"smpte2084", "arib-std-b67"}


def main_video(info):
    pictures = []
    for stream in streams(info, "video"):
        disposition = stream.get("disposition") or {}
        if disposition.get("attached_pic") == 1:
            continue
        if stream.get("codec_name") in {"mjpeg", "png", "gif"}:
            continue
        pictures.append(stream)
    if not pictures:
        raise RuntimeError("no picture")
    return max(pictures, key=lambda stream: int(stream.get("height") or 0) * int(stream.get("width") or 0))


_CAREFUL_SCALE = None


def set_picture_mode(hd):
    """720p at 2 GB per 100 minutes, or 1080p at 4 GB. The fit rules stay the same."""
    global FRAME_W, FRAME_H, TARGET_BYTES, _CAREFUL_SCALE
    if hd:
        FRAME_W, FRAME_H = 1920, 1080
        default_bytes = "4000000000"
    else:
        FRAME_W, FRAME_H = 1280, 720
        default_bytes = "2000000000"
    TARGET_BYTES = int(os.environ.get("AUDIOBOOST_TARGET_BYTES", default_bytes))
    _CAREFUL_SCALE = None


def frame_fit():
    """Width and height expressions that touch the selected frame.

    The picture is scaled up or down until it hits an edge. It is never
    stretched, and a small 4:3 frame is not left floating in the middle.
    """
    width = f"trunc(iw*sar*min({FRAME_W}/max(iw*sar\\,1)\\,{FRAME_H}/max(ih\\,1))/2)*2"
    height = f"trunc(ih*min({FRAME_W}/max(iw*sar\\,1)\\,{FRAME_H}/max(ih\\,1))/2)*2"
    return width, height


def careful_scale():
    """Same 720p fit. zimg when the build has it, otherwise the scaler already proven."""
    global _CAREFUL_SCALE
    if _CAREFUL_SCALE is not None:
        return _CAREFUL_SCALE
    with _cache_lock:
        if _CAREFUL_SCALE is not None:
            return _CAREFUL_SCALE
        proc = run([FFMPEG, "-hide_banner", "-filters"], timeout=30)
        tokens = set(((proc.stdout or "") + (proc.stderr or "")).split())
        width, height = frame_fit()
        if "zscale" in tokens:
            _CAREFUL_SCALE = f"zscale=w={width}:h={height}:filter=lanczos"
        else:
            _CAREFUL_SCALE = f"scale=w={width}:h={height}:flags=lanczos"
        return _CAREFUL_SCALE


def sdr_color_params(stream):
    """Color labels for a 10-bit SDR frame. Unknown sources are tagged as normal HD."""
    primaries = (stream.get("color_primaries") or "").lower()
    transfer = (stream.get("color_transfer") or "").lower()
    space = (stream.get("color_space") or "").lower()
    known_primaries = {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m"}
    known_transfer = {"bt709", "smpte170m", "bt470m", "bt470bg", "gamma22", "gamma28", "iec61966-2-1"}
    known_space = {"bt709", "smpte170m", "bt470bg", "smpte240m", "fcc"}
    if primaries not in known_primaries or transfer not in known_transfer or space not in known_space:
        primaries, transfer, space = "bt709", "bt709", "bt709"
    return f"setparams=color_primaries={primaries}:color_trc={transfer}:colorspace={space}"


def picture_filter(stream, ten_bit, simple=False, ten_bit_format="p010le", burn_path=None):
    parts = []
    field = (stream.get("field_order") or "").lower()
    if field not in {"", "progressive", "unknown"}:
        parts.append("yadif")
    if simple:
        # Used only after the careful fit rejects this file. Same fill, plain scaler.
        width, height = frame_fit()
        parts.append(f"scale=w={width}:h={height}:flags=lanczos")
        parts.append("setsar=1")
        parts.append(f"pad={FRAME_W}:{FRAME_H}:(ow-iw)/2:(oh-ih)/2:black")
        if burn_path:
            parts.append(subtitle_burn_filter(burn_path))
        parts.append("format=yuv420p")
        return ",".join(parts)
    # Fill the frame on one axis, then pad the other. 4:3 stays full
    # height with side bars. Wider than 16:9 keeps bars on the top and bottom.
    parts.append(careful_scale())
    parts.append("setsar=1")
    parts.append(f"pad={FRAME_W}:{FRAME_H}:(ow-iw)/2:(oh-ih)/2:black")
    if burn_path:
        parts.append(subtitle_burn_filter(burn_path))
    if ten_bit:
        # 10-bit keeps gradients in the dark. The format step drops the color
        # labels, so put the source's own SDR labels back. Only HDR gets HDR tags.
        parts.append(f"format={ten_bit_format}")
        if is_hdr(stream):
            transfer = "arib-std-b67" if (stream.get("color_transfer") or "").lower() == "arib-std-b67" else "smpte2084"
            parts.append(f"setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc")
        else:
            parts.append(sdr_color_params(stream))
    else:
        parts.append("format=yuv420p")
    return ",".join(parts)


def standard_video_bitrate():
    """Picture rate that leaves a 1 hour 40 minute movie at the target size, with audio."""
    audio_bytes = AUDIO_BPS / 8.0 * STANDARD_SECONDS
    video_bytes = TARGET_BYTES * 0.99 - audio_bytes
    return max(150_000, int(video_bytes * 8 / STANDARD_SECONDS))


def bitrate_of(stream):
    rate = finite(stream.get("bit_rate"))
    if rate and rate >= 1000:
        return int(rate)
    tags = stream.get("tags") or {}
    for key, value in tags.items():
        if str(key).lower().startswith("bps"):
            rate = finite(value)
            if rate and rate >= 1000:
                return int(rate)
    return None


def source_video_bitrate(path, info):
    video = main_video(info)
    rate = bitrate_of(video)
    if rate:
        return rate
    duration = duration_of(info)
    if duration <= 0:
        return None
    try:
        total = path.stat().st_size * 8 / duration
    except OSError:
        return None
    audio = 0
    for stream in streams(info, "audio"):
        audio += bitrate_of(stream) or 192_000
    estimated = total - audio - 20_000
    if estimated >= 80_000:
        return int(estimated)
    return None


def output_video_bitrate(path, info):
    target = standard_video_bitrate()
    source = source_video_bitrate(path, info)
    if source and source < target:
        return int(source)
    return target


def picture_size(info):
    try:
        video = main_video(info)
    except RuntimeError:
        return 0, 0
    return int(video.get("width") or 0), int(video.get("height") or 0)


def leave_picture(info, path):
    """True when a new encode would not shrink the picture enough to be worth it.

    A file a little over the 2 GB target is already near the rate this app
    writes. Encoding it again at that rate adds banding and smears detail.
    """
    try:
        video = main_video(info)
    except RuntimeError:
        return False
    if (video.get("codec_name") or "") not in {"hevc", "h264"}:
        return False
    field = (video.get("field_order") or "").lower()
    if field not in {"", "progressive", "unknown"}:
        return False
    rate = source_video_bitrate(path, info)
    if not rate:
        return False
    # A picture smaller than this frame still has to be scaled up to fill it.
    if not fills_frame(video):
        return False
    return rate <= int(standard_video_bitrate() * LEAVE_RATIO)


def fills_frame(video):
    """True when the picture is already large enough to touch the selected frame."""
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        return False
    display = float(width)
    sar = video.get("sample_aspect_ratio") or "1:1"
    if sar not in {"1:1", "0:1", "N/A", ""} and ":" in str(sar):
        num, den = str(sar).split(":", 1)
        try:
            if float(den) != 0:
                display = width * float(num) / float(den)
        except ValueError:
            pass
    return min(FRAME_W / display, FRAME_H / height) <= 1.0


def already_done(info, path, compress):
    """True when this file needs no compress and no boost.

    Compress wants the finished picture, one boosted track, and English
    subtitles. The audio app only needs the boosted track to already be there.
    """
    if compress:
        return already_finished(info, path)
    return existing_boost(info) is not None


def already_finished(info, path):
    """True only when this file is already what compress would write.

    A file that only went through the audio step still has the original
    picture, and usually the original audio too. The AudioBoost name does
    not count. A large picture is not finished. A picture already near the
    target size counts only when the audio and subtitles are already the
    compress result.
    """
    if not picture_matches_output(info, path) and not leave_picture(info, path):
        return False
    audios = streams(info, "audio")
    if existing_boost(info) is None:
        return False
    # With the strip option on, a leftover original track means the file still needs work.
    if STRIP_AUDIO and len(audios) != 1:
        return False
    return all(english_sub_stream(stream) for stream in streams(info, "subtitle"))


def picture_matches_output(info, path):
    """True when encoding again would write the picture this file already has.

    The compress path always lands on the selected frame and never raises the
    rate. A frame that is already that size, already HEVC or H.264, and
    already at or under that rate is copied.
    """
    try:
        video = main_video(info)
    except RuntimeError:
        return False
    if (video.get("codec_name") or "") not in {"hevc", "h264"}:
        return False
    field = (video.get("field_order") or "").lower()
    if field not in {"", "progressive", "unknown"}:
        return False
    if int(video.get("width") or 0) != FRAME_W or int(video.get("height") or 0) != FRAME_H:
        return False
    sar = video.get("sample_aspect_ratio") or "1:1"
    if sar not in {"1:1", "0:1", "N/A"}:
        return False
    pix = (video.get("pix_fmt") or "").lower()
    if is_hdr(video):
        if video.get("codec_name") != "hevc" or pix not in {"p010le", "yuv420p10le"}:
            return False
    elif pix not in {"yuv420p", "yuvj420p"}:
        return False
    rate = source_video_bitrate(path, info)
    if not rate:
        return False
    return rate <= int(standard_video_bitrate() * 1.05)


def gb_text(size):
    if size < 1_000_000_000:
        return f"{max(1, int(round(size / 1_000_000)))} MB"
    return f"{size / 1_000_000_000:.2f} GB"


_ENCODERS = None


def video_encoders():
    global _ENCODERS
    if _ENCODERS is not None:
        return _ENCODERS
    with _cache_lock:
        if _ENCODERS is not None:
            return _ENCODERS
        proc = run([FFMPEG, "-hide_banner", "-encoders"], timeout=30)
        text = (proc.stdout or "") + (proc.stderr or "")
        order = ("libx265", "hevc_videotoolbox", "h264_videotoolbox", "libx264")
        found = [name for name in order if name in text]
        _ENCODERS = found or ["libx264"]
        return _ENCODERS


def x265_params(pass_number=None, stats_path=None):
    """Dark-biased rate control. Pass 1 finds the hard scenes. Pass 2 spends the bits there."""
    parts = [
        "log-level=error",
        "aq-mode=3",
        "aq-strength=1.1",
        "psy-rd=2.0",
        "psy-rdoq=1.0",
        "deblock=-1,-1",
    ]
    if pass_number and stats_path:
        # The stats path is one colon-separated value, so it cannot contain either.
        parts = [f"pass={int(pass_number)}", f"stats={stats_path}", "slow-firstpass=0", *parts]
    return ":".join(parts)


def clear_x265_stats(path):
    if not path:
        return
    for suffix in ("", ".cutree", ".temp", ".cutree.temp"):
        try:
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        except OSError:
            pass


def video_encode_args(encoder, video_bps, ten_bit, x265_pass=None, stats_path=None):
    rate = f"{max(1, int(round(video_bps / 1000)))}k"
    if encoder == "hevc_videotoolbox":
        args = [
            "-c:v", "hevc_videotoolbox",
            "-profile:v", "main10" if ten_bit else "main",
            "-prio_speed", "0",
            "-power_efficient", "0",
            "-spatial_aq", "1",
            "-pix_fmt", "p010le" if ten_bit else "yuv420p",
        ]
    elif encoder == "libx265":
        # 10-bit for every real shrink, including SDR. That is what holds the blacks together.
        args = [
            "-c:v", "libx265",
            "-preset", "fast",
            "-profile:v", "main10" if ten_bit else "main",
            "-pix_fmt", "yuv420p10le" if ten_bit else "yuv420p",
            "-tag:v", "hvc1",
            "-x265-params", x265_params(x265_pass, stats_path),
        ]
    elif encoder == "h264_videotoolbox":
        args = [
            "-c:v", "h264_videotoolbox",
            "-profile:v", "high",
            "-prio_speed", "0",
            "-power_efficient", "0",
            "-pix_fmt", "yuv420p",
        ]
    else:
        args = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    # One average rate for every movie. Two passes decide where those bits go.
    # The rate is never raised above the source.
    args += ["-b:v", rate]
    return args


def build_compress_command(
    source, info, reading, destination, external_subs, include_internal_subs,
    video_encoder, audio_encoder, video_bps, audio_bps, decode_apple=False,
    chapters=True, metadata=True, simple_picture=False,
    burn_path=None, burn_target=None, copy_picture=False,
    x265_pass=None, stats_path=None,
):
    video = main_video(info)
    audios = streams(info, "audio")
    subs = [stream for stream in streams(info, "subtitle") if english_sub_stream(stream)] if include_internal_subs else []
    copy_index = reading.get("_copy_boost")
    if copy_index is None:
        primary = next((stream for stream in audios if (stream.get("disposition") or {}).get("default") == 1), audios[0])
    else:
        primary = next(stream for stream in audios if stream["index"] == copy_index)
    burned = bool(burn_path)
    if burned:
        subs, external_subs = omit_burned_subtitle(subs, external_subs, burn_target)
    # x265 stays 10-bit for SDR too. Hardware stays 8-bit unless the source is HDR.
    if copy_picture or simple_picture:
        ten_bit = False
    elif video_encoder == "libx265":
        ten_bit = True
    else:
        ten_bit = is_hdr(video) and video_encoder == "hevc_videotoolbox"
    ten_bit_format = "yuv420p10le" if video_encoder == "libx265" else "p010le"
    cmd = [FFMPEG, "-y", "-hide_banner", "-nostats"]
    if x265_pass == 1:
        # Video only. The second pass muxes the audio with the same picture filter.
        picture = f"[0:{video['index']}]{picture_filter(video, ten_bit, simple_picture, ten_bit_format, burn_path)}[picture]"
        cmd += ["-i", str(source), "-filter_complex", picture, "-map", "[picture]"]
        cmd += video_encode_args(video_encoder, video_bps, ten_bit, 1, stats_path)
        cmd += ["-an", "-f", "null", "-"]
        return cmd
    if decode_apple and copy_index is None:
        cmd += ["-c:a", "aac_at"]
    cmd += ["-i", str(source)]
    for sub in external_subs:
        cmd += ["-i", str(sub)]
    if copy_picture:
        # The frame is already what this app would write. Do not encode it again.
        if copy_index is None:
            cmd += ["-filter_complex", f"[0:{primary['index']}]{boost_filter(reading)}[boost]"]
            audio_map = "[boost]"
        else:
            audio_map = f"0:{copy_index}"
        cmd += ["-map", f"0:{video['index']}", "-map", audio_map]
    else:
        picture = f"[0:{video['index']}]{picture_filter(video, ten_bit, simple_picture, ten_bit_format, burn_path)}[picture]"
        if copy_index is None:
            graph = picture + f";[0:{primary['index']}]{boost_filter(reading)}[boost]"
            audio_map = "[boost]"
        else:
            # The boosted track is already in the file. Copy it. Other tracks stay only when asked.
            graph = picture
            audio_map = f"0:{copy_index}"
        cmd += ["-filter_complex", graph, "-map", "[picture]", "-map", audio_map]
    kept_audio = []
    if not STRIP_AUDIO:
        # The boosted track stays first. Every other audio track is copied after it.
        kept_audio = [stream for stream in audios if copy_index is None or stream["index"] != copy_index]
        for stream in kept_audio:
            cmd += ["-map", f"0:{stream['index']}"]
    for stream in subs:
        cmd += ["-map", f"0:{stream['index']}"]
    for index in range(len(external_subs)):
        cmd += ["-map", f"{index + 1}:0"]
    cmd += container_args(info, chapters, metadata)
    cmd += ["-disposition:v:0", "default"]
    for index, role in enumerate(subtitle_dispositions(subs, external_subs, primary, burned)):
        cmd += [f"-disposition:s:{index}", role]
    for offset, subpath in enumerate(external_subs):
        language, title = subtitle_label(subpath)
        stream_index = len(subs) + offset
        if language:
            cmd += [f"-metadata:s:s:{stream_index}", f"language={language}"]
        if title:
            cmd += [f"-metadata:s:s:{stream_index}", f"title={title}"]
    if copy_picture:
        cmd += ["-c:v", "copy"]
    else:
        cmd += video_encode_args(video_encoder, video_bps, ten_bit, x265_pass, stats_path)
    if copy_index is None:
        cmd += ["-c:a:0", audio_encoder, "-b:a:0", f"{max(1, audio_bps // 1000)}k", "-ac:a:0", "2"]
    else:
        cmd += ["-c:a:0", "copy"]
    for index in range(1, len(kept_audio) + 1):
        cmd += [f"-c:a:{index}", "copy"]
    cmd += subtitle_codec_args(subs, external_subs)
    cmd += ["-metadata:s:a:0", "title=AudioBoost Stereo", "-disposition:a:0", "default"]
    primary_language = language_of(primary)
    if primary_language:
        cmd += ["-metadata:s:a:0", f"language={primary_language}"]
    for index, stream in enumerate(kept_audio, start=1):
        cmd += [f"-disposition:a:{index}", "0"]
        title = (stream.get("tags") or {}).get("title")
        language = language_of(stream)
        if title:
            cmd += [f"-metadata:s:a:{index}", f"title={title}"]
        if language:
            cmd += [f"-metadata:s:a:{index}", f"language={language}"]
    cmd.append(str(destination))
    return cmd


def classify_failure(err):
    text = (err or "").lower()
    if "timed out" in text:
        return "timeout"
    if "no space left" in text or "disk full" in text or "not enough free space" in text:
        return "space"
    # A burn failure names the subtitles filter. That has to win over a stored subtitle track.
    if any(token in text for token in ("parsed_subtitles", "filter 'subtitles'", "no such filter: 'subtitles'")):
        return "burn"
    # The encoder name also appears in the stream map when a subtitle cannot be stored.
    if any(token in text for token in ("subtitle", "mov_text", "tx3g", "subrip", "hdmv_pgs", "dvd_subtitle")):
        return "subs"
    if "duration changed" in text or "chapter" in text:
        return "chapters"
    if any(token in text for token in ("loudnorm", "measured_i", "no loudness", "no measurable loudness")):
        return "audio"
    if "audiotoolbox" in text or "audio toolbox" in text:
        return "audio_encoder"
    if any(token in text for token in ("parsed_aresample", "filter 'aresample'", "resampler=soxr")):
        return "audio"
    if "error setting profile" in text or "cannot create compression session" in text or "incompatible profile" in text:
        return "video_encoder"
    if "error while opening encoder" in text:
        if "aac" in text and not any(token in text for token in ("videotoolbox", "libx264", "libx265", "hevc")):
            return "audio_encoder"
        return "video_encoder"
    if any(token in text for token in (
        "error reinitializing filters",
        "error initializing filter",
        "parsed_scale",
        "parsed_zscale",
        "parsed_pad",
        "parsed_setsar",
        "picture is",
    )):
        return "picture"
    if any(token in text for token in (
        "video was not copied",
        "was not compressed",
        "only the boosted",
    )):
        return "stop"
    if any(token in text for token in (
        "could not write header",
        "incorrect codec parameters",
        "function not implemented",
        "invalid data",
        "malformed",
        "udta",
        "invalid argument",
    )):
        return "mux"
    return "other"


def one_step(state, kind, compress, encoder_count, has_external, has_internal):
    """Change one thing that matches this failure. Header failures are cheap."""
    if kind in {"timeout", "space", "stop", None}:
        return None
    state = dict(state)
    if state.get("copy_picture"):
        # The copy did not land. Encode the picture on the next try.
        state["copy_picture"] = False
        return state

    def drop_subs():
        if state["subs"] == "all" and has_external:
            state["subs"] = "internal" if has_internal else "none"
            return True
        if state["subs"] != "none":
            state["subs"] = "none"
            return True
        return False

    def drop_chapters():
        if state["chapters"]:
            state["chapters"] = False
            return True
        return False

    def drop_metadata():
        if state["metadata"]:
            state["metadata"] = False
            return True
        return False

    def plain():
        if not state["plain"]:
            state["plain"] = True
            return True
        return False

    def simple():
        if compress and not state["simple_picture"]:
            state["simple_picture"] = True
            return True
        return False

    def main_only():
        if not compress and not state["main_video_only"]:
            state["main_video_only"] = True
            return True
        return False

    def next_audio():
        if state["audio"] == "aac_at":
            state["audio"] = "aac"
            return True
        return False

    def next_video():
        if compress and state["video_index"] + 1 < encoder_count:
            state["video_index"] += 1
            return True
        return False

    def drop_burn():
        if state.get("burn"):
            state["burn"] = False
            return True
        return False

    order = {
        "burn": (drop_burn,),
        "subs": (drop_burn, drop_subs),
        "chapters": (drop_chapters,),
        "audio": (plain, next_audio),
        "picture": (drop_burn, simple, next_video),
        "audio_encoder": (next_audio, plain),
        "video_encoder": (next_video, simple),
        "mux": (drop_burn, drop_metadata, drop_chapters, drop_subs, main_only, plain, simple, next_audio, next_video),
        "other": (drop_burn, drop_subs, drop_chapters, drop_metadata, main_only, plain, simple, next_audio, next_video),
    }.get(kind)
    if not order:
        return None
    for step in order:
        if step():
            return state
    return None


def fallback_note(before, after):
    if before["subs"] != after["subs"]:
        if after["subs"] == "none":
            return "Trying without subtitles"
        return "Trying without extra subtitle files"
    if before["chapters"] and not after["chapters"]:
        return "Trying without chapters"
    if before["metadata"] and not after["metadata"]:
        return "Trying without the source labels"
    if not before["plain"] and after["plain"]:
        return "Using a simpler loudness pass"
    if not before["simple_picture"] and after["simple_picture"]:
        return "Using a simpler picture fit"
    if not before["main_video_only"] and after["main_video_only"]:
        return "Trying with the main picture only"
    if before["audio"] != after["audio"]:
        return "Trying the built-in audio encoder"
    if before["video_index"] != after["video_index"]:
        return "Trying another picture encoder"
    if before.get("burn") and not after.get("burn"):
        return "Leaving words off the picture"
    return "Trying a simpler copy of this file"


def state_key(state):
    return tuple(state[name] for name in (
        "subs", "chapters", "metadata", "plain", "simple_picture",
        "main_video_only", "video_index", "audio", "burn", "copy_picture",
    ))


def reading_for(reading, state, channels):
    if not state["plain"] or reading.get("_plain"):
        return reading
    return {"_plain": True, "_prefix": reading.get("_prefix") or downmix_prefix(channels)}


def short_error(err):
    lines = []
    for line in str(err or "").splitlines():
        text = " ".join(line.strip().split())
        if not text:
            continue
        lower = text.lower()
        if lower.startswith(("frame=", "size=", "progress=")):
            continue
        if "speed=" in lower and "bitrate=" in lower and "fps=" in lower:
            continue
        lines.append(text)
    def rank(text):
        lower = text.lower()
        score = 0
        if any(token in lower for token in (
            "not supported", "invalid", "impossible", "no space", "timed out",
            "duration changed", "picture is", "no loudness", "no measurable",
        )):
            score += 3
        if any(token in lower for token in ("error", "fail", "missing", "could not")):
            score += 1
        # The header line is the trailer. The line above it says which stream broke.
        if "could not write header" in lower:
            score -= 2
        return score

    picked = ""
    best = 0
    for text in lines:
        score = rank(text)
        if score > best:
            best = score
            picked = text
    if not picked and lines:
        picked = lines[-1]
    if not picked:
        picked = "could not write the file"
    if "] " in picked:
        picked = picked.split("] ", 1)[1]
    if len(picked) > 110:
        picked = picked[:107] + "..."
    return picked


class MovieError(RuntimeError):
    def __init__(self, summary, detail):
        super().__init__(summary)
        self.detail = detail


def fail_line(name, detail):
    reason = short_error(detail)
    shown = name if len(name) <= 42 else name[:39] + "..."
    message = f"FAIL {shown} :: {reason}. Original left alone."
    if len(message) > 150:
        message = message[:147] + "..."
    return message


def report_fail(batch, name, detail):
    # One movie can show the failure on the window. Several movies keep going,
    # and the log holds the reason so the status line is not stuck on one file.
    line = fail_line(name, detail)
    if batch is not None and batch.slots > 1:
        log(line)
    else:
        say(line)
    return line


def listed_subs(info, compress):
    subs = streams(info, "subtitle")
    if compress:
        subs = [stream for stream in subs if english_sub_stream(stream)]
    return subs


def write_movie(source, info, reading, destination, timeout, root, batch, file_size, compress):
    duration = duration_of(info)
    encoders = video_encoders() if compress else ["copy"]
    external = subtitle_files(source.parent, source, root)
    if compress:
        external = [path for path in external if english_sidecar(path)]
    has_external = bool(external)
    has_internal = bool(listed_subs(info, compress))
    audios = streams(info, "audio")
    primary = next((stream for stream in audios if (stream.get("disposition") or {}).get("default") == 1), audios[0])
    channels = int(primary.get("channels") or 2)
    decode_apple = all(stream.get("codec_name") == "aac" for stream in audios)
    video_bps = output_video_bitrate(source, info) if compress else 0
    label = "Compressing" if compress else "Writing the file"
    if compress and reading.get("_copy_boost") is not None:
        start_weight = 0.0
    else:
        start_weight = 0.12 if compress else 0.35
    state = {
        "subs": "all" if has_external else ("internal" if has_internal else "none"),
        "chapters": chapters_ok(info),
        "metadata": True,
        "plain": bool(reading.get("_plain")),
        "simple_picture": False,
        "main_video_only": False,
        "video_index": 0,
        "audio": "aac_at",
        "burn": False,
        "copy_picture": False,
    }
    burn_file = None
    burn_target = translation_target(streams(info, "subtitle"), external, primary)
    if compress and burn_target and text_burn_available() and (burn_target.get("stream") is None or (burn_target["stream"].get("codec_name") or "").lower() not in BITMAP_SUBS):
        burn_file = destination.with_suffix(".srt")
        if write_burn_srt(source, burn_target, burn_file):
            state["burn"] = True
            note = "Adding translated lines" if burn_target["reason"] == "forced" else "Adding the English translation"
            show_phase(note, batch)
        else:
            burn_file.unlink(missing_ok=True)
            burn_file = None
    if burn_target and not state["burn"]:
        note = "Translated lines will turn on" if burn_target["reason"] == "forced" else "English translation will turn on"
        show_phase(note, batch)
    if compress and not state["burn"] and (picture_matches_output(info, source) or leave_picture(info, source)):
        state["copy_picture"] = True
        label = "Copying the picture"
    seen = set()
    last_error = "could not write the file"
    long_retries = 0
    # /tmp keeps the stats path free of spaces and colons. x265 splits on both.
    stats_path = Path(f"/tmp/ab-{hashlib.sha1(str(source).encode()).hexdigest()[:16]}.log")
    try:
        for _ in range(8):
            key = state_key(state)
            if key in seen:
                break
            seen.add(key)
            destination.unlink(missing_ok=True)
            chosen_external = external if state["subs"] == "all" else []
            include_internal = state["subs"] in {"all", "internal"}
            active = reading_for(reading, state, channels)
            use_apple = state["audio"] == "aac_at" and decode_apple
            if compress:
                command = build_compress_command(
                    source, info, active, destination, chosen_external, include_internal,
                    encoders[state["video_index"]], state["audio"], video_bps, AUDIO_BPS, use_apple,
                    chapters=state["chapters"], metadata=state["metadata"],
                    simple_picture=state["simple_picture"],
                    burn_path=burn_file if state["burn"] else None,
                    burn_target=burn_target,
                    copy_picture=state["copy_picture"],
                )
            else:
                command = build_command(
                    source, info, active, destination, chosen_external, include_internal,
                    state["audio"], use_apple,
                    chapters=state["chapters"], metadata=state["metadata"],
                    main_video_only=state["main_video_only"],
                )
            try:
                started = time.time()
                encoder_name = encoders[state["video_index"]] if compress else "copy"
                two_pass = (
                    compress
                    and not state["copy_picture"]
                    and not state["simple_picture"]
                    and encoder_name == "libx265"
                )
                if two_pass:
                    clear_x265_stats(stats_path)
                    span = 1.0 - start_weight
                    mid = start_weight + 0.45 * span
                    analysis = build_compress_command(
                        source, info, active, destination, chosen_external, include_internal,
                        encoder_name, state["audio"], video_bps, AUDIO_BPS, use_apple,
                        chapters=state["chapters"], metadata=state["metadata"],
                        simple_picture=state["simple_picture"],
                        burn_path=burn_file if state["burn"] else None,
                        burn_target=burn_target,
                        copy_picture=False,
                        x265_pass=1,
                        stats_path=stats_path,
                    )
                    code, err = ffmpeg_job(
                        analysis, timeout, duration, "First pass", start_weight, mid, batch, file_size,
                    )
                    if code == 0:
                        command = build_compress_command(
                            source, info, active, destination, chosen_external, include_internal,
                            encoder_name, state["audio"], video_bps, AUDIO_BPS, use_apple,
                            chapters=state["chapters"], metadata=state["metadata"],
                            simple_picture=state["simple_picture"],
                            burn_path=burn_file if state["burn"] else None,
                            burn_target=burn_target,
                            copy_picture=False,
                            x265_pass=2,
                            stats_path=stats_path,
                        )
                        code, err = ffmpeg_job(
                            command, timeout, duration, "Second pass", mid, 1.0, batch, file_size,
                        )
                else:
                    phase = "Copying the picture" if state.get("copy_picture") else label
                    code, err = ffmpeg_job(
                        command, timeout, duration, phase, start_weight, 1.0, batch, file_size,
                    )
                elapsed = time.time() - started
            except RuntimeError as exc:
                if "timed out" in str(exc).lower():
                    raise
                code, err, elapsed = 1, str(exc), 0.0
            if code == 0 and destination.exists() and destination.stat().st_size > 0:
                try:
                    output_ok(info, destination, compress, source)
                    return destination.stat().st_size
                except RuntimeError as exc:
                    err = str(exc)
                    destination.unlink(missing_ok=True)
            last_error = err or last_error
            kind = classify_failure(last_error)
            if kind == "space":
                raise RuntimeError("not enough free space")
            if kind == "timeout":
                raise RuntimeError("timed out")
            if elapsed >= 20:
                if long_retries >= 1:
                    break
                long_retries += 1
            nxt = one_step(state, kind, compress, len(encoders), has_external, has_internal)
            if nxt is None or state_key(nxt) in seen:
                break
            label = fallback_note(state, nxt)
            log(f"Retry: {label} ({short_error(last_error)})")
            state = nxt
        raise MovieError(short_error(last_error), last_error)
    finally:
        if burn_file:
            burn_file.unlink(missing_ok=True)
        clear_x265_stats(stats_path)


def encode_compressed(source, info, reading, destination, timeout, root, batch=None, file_size=0):
    actual = write_movie(
        source, info, reading, destination, timeout, root, batch, file_size, True,
    )
    show_phase(gb_text(actual), batch)


def compressed_match(candidate, source_duration):
    try:
        info = probe(candidate)
        size = candidate.stat().st_size
    except (RuntimeError, OSError):
        return False
    existing = duration_of(info)
    if not source_duration or existing <= 0:
        return False
    if abs(existing - source_duration) > max(5.0, source_duration * 0.02):
        return False
    try:
        video = main_video(info)
    except RuntimeError:
        return False
    audios = streams(info, "audio")
    if STRIP_AUDIO:
        if len(audios) != 1:
            return False
    elif existing_boost(info) is None:
        return False
    floor = min(20_000_000, int(TARGET_BYTES * 0.05))
    if size <= floor:
        return False
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width == FRAME_W and height == FRAME_H:
        return True
    # A picture left at its original size is finished only when a new encode
    # would not have shrunk it. A large 1080p with the same name is not done.
    if (video.get("codec_name") or "") not in {"hevc", "h264"}:
        return False
    rate = source_video_bitrate(candidate, info)
    if not rate:
        return False
    return rate <= int(standard_video_bitrate() * LEAVE_RATIO)


def encode(source, info, reading, destination, timeout, root, batch=None, file_size=0):
    write_movie(source, info, reading, destination, timeout, root, batch, file_size, False)


def output_ok(source_info, output_path, compress=False, source_path=None):
    info = probe(output_path)
    out_video = streams(info, "video")
    out_audio = streams(info, "audio")
    if not out_video or not out_audio:
        raise RuntimeError("output is missing the picture or the audio")
    old = duration_of(source_info)
    new = duration_of(info)
    if abs(new - old) > max(5.0, old * 0.02):
        raise RuntimeError(f"duration changed from {old:.1f}s to {new:.1f}s")
    if compress:
        if STRIP_AUDIO:
            if len(out_audio) != 1:
                raise RuntimeError("output should have only the boosted stereo track")
        else:
            if existing_boost(info) is None:
                raise RuntimeError("output is missing the boosted stereo track")
            source_had_boost = existing_boost(source_info) is not None
            expected = len(streams(source_info, "audio")) + (0 if source_had_boost else 1)
            if len(out_audio) != expected:
                raise RuntimeError("output is missing an audio track")
        video = main_video(info)
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        if video.get("codec_name") not in {"hevc", "h264"}:
            raise RuntimeError("picture was not compressed")
        if width == FRAME_W and height == FRAME_H:
            return
        # A near-target picture is copied at its own size. Anything else must be the selected frame.
        source_video = main_video(source_info)
        same_size = (
            width == int(source_video.get("width") or 0)
            and height == int(source_video.get("height") or 0)
        )
        if same_size and source_path is not None and leave_picture(source_info, source_path):
            return
        raise RuntimeError(f"picture is {width}x{height}")
    if len(out_audio) < len(streams(source_info, "audio")) + 1:
        raise RuntimeError("output is missing the picture or the new stereo track")
    source_videos = streams(source_info, "video")
    source_codecs = [stream.get("codec_name") for stream in source_videos]
    out_codecs = [stream.get("codec_name") for stream in out_video]
    if source_codecs != out_codecs:
        # A cover or a second broken picture can be left out. The movie picture stays a copy.
        try:
            same_main = main_video(info).get("codec_name") == main_video(source_info).get("codec_name")
        except RuntimeError:
            same_main = False
        if not same_main or len(out_video) > len(source_videos):
            raise RuntimeError("video was not copied")


def path_kind(path, tries=6):
    """dir, other, missing, or error.

    The tape drive can answer ENOENT for a moment during a big write.
    Path.is_dir() and Path.exists() turn that error into False, so the
    folder looks gone and the next listing fails the finished movie.
    stat() raises, and a short wait lets the folder come back.
    """
    last = "missing"
    for attempt in range(tries):
        try:
            mode = path.stat().st_mode
        except FileNotFoundError:
            last = "missing"
        except OSError:
            last = "error"
        else:
            return "dir" if stat.S_ISDIR(mode) else "other"
        if attempt + 1 < tries:
            time.sleep(0.25)
    return last


def list_names(path):
    last = None
    for attempt in range(6):
        try:
            return os.listdir(path)
        except OSError as exc:
            last = exc
            if attempt < 5:
                time.sleep(0.25)
    if isinstance(last, FileNotFoundError):
        return []
    raise last


def delete_tree(path):
    kind = path_kind(path)
    if kind == "missing":
        return
    if kind == "error":
        raise OSError(2, "could not see the original", str(path))
    last = None
    for _ in range(4):
        try:
            if kind == "dir":
                shutil.rmtree(path)
            else:
                path.unlink()
            return
        except FileNotFoundError as exc:
            last = exc
            kind = path_kind(path, tries=3)
            if kind == "missing":
                return
            if kind not in {"dir", "other"}:
                continue
        except OSError as exc:
            last = exc
            time.sleep(0.25)
            kind = path_kind(path, tries=3)
            if kind == "missing":
                return
            if kind not in {"dir", "other"}:
                continue
    if last is not None:
        raise last


def remove_original(source, root, movies):
    # The new file is already in Processed. A drive blip while deleting the
    # original must not turn that finished movie into a failure.
    try:
        cleanup(source, root, movies)
    except Exception as exc:
        log(f"Could not remove the original ({exc})")


def cleanup(source, root, movies):
    # One movie per subfolder, so two cleanups do not share a parent.
    # The lock keeps loose files in the dropped folder from racing.
    with _cleanup_lock:
        _cleanup(source, root, movies)


def _cleanup(source, root, movies):
    parent = source.parent
    nested = [other for other in movies if other != source and (other == parent or parent in other.parents)]
    if parent != root and not nested:
        kind = path_kind(parent)
        if kind == "missing":
            return
        if kind == "dir":
            delete_tree(parent)
            return
        if kind == "error":
            log("Could not remove the original folder")
            return
    stem = source.stem.lower()
    delete_tree(source)
    names = list_names(parent)
    for name in names:
        path = parent / name
        lowered = name.lower()
        if lowered.startswith("._") or lowered == ".ds_store":
            path.unlink(missing_ok=True)
            continue
        if lowered == "processed":
            continue
        if path.is_dir() and lowered in SKIP_DIRS | {"subs", "subtitles", "subtitle"}:
            delete_tree(path)
            continue
        if path.suffix.lower() in {".nfo", ".txt", ".jpg", ".jpeg", ".png", ".srt", ".ass", ".ssa", ".sub", ".idx", ".url", ".torrent", ".sfv", ".md5", ".nzb", ".html"}:
            if stem in lowered or path.stem.lower() == stem:
                path.unlink(missing_ok=True)


def folder_has_video(folder):
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [name for name in dirnames if not name.startswith(".") and name.lower() != "processed"]
        for name in filenames:
            if name.startswith("._"):
                continue
            if name.lower().endswith((".mkv", ".mp4", ".m4v")):
                return True
    return False


def sweep_leftovers(root):
    if folder_has_video(root) or not root.is_dir():
        return
    junk_ext = {
        ".nfo", ".txt", ".jpg", ".jpeg", ".png", ".srt", ".ass", ".ssa", ".sub", ".idx",
        ".url", ".torrent", ".sfv", ".md5", ".nzb", ".html", ".exe",
    }
    junk_dirs = SKIP_DIRS | {"subs", "subtitles", "subtitle"}
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        folder = Path(dirpath)
        for name in filenames:
            path = folder / name
            if name.startswith("._") or name == ".DS_Store" or path.suffix.lower() in junk_ext:
                path.unlink(missing_ok=True)
        for name in dirnames:
            child = folder / name
            if not child.exists() or name.lower() == "processed":
                continue
            if name.lower() in junk_dirs or not any(child.iterdir()):
                shutil.rmtree(child, ignore_errors=True)
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()


def work_file(processed, source):
    folder = processed / ".working"
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(str(source).encode()).hexdigest()[:16]
    return folder / f"{digest}.mkv"


def clear_working(processed):
    folder = processed / ".working"
    if not folder.exists():
        return
    for child in folder.iterdir():
        child.unlink(missing_ok=True)
    if not any(folder.iterdir()):
        folder.rmdir()


class DiskReserve:
    """Hold space for movies that have started so the next one cannot oversubscribe the disk.

    The file being written also uses real free space, so this count is deliberately high.
    """

    def __init__(self, folder):
        self.folder = folder
        self.reserved = 0
        self.lock = threading.Lock()
        self.stopped = False

    def take(self, needed):
        with self.lock:
            if self.stopped:
                return "stopped"
            try:
                free = shutil.disk_usage(self.folder).free
            except OSError:
                free = 0
            if free - self.reserved < needed:
                self.stopped = True
                return "fatal"
            self.reserved += needed
            return "ok"

    def release(self, needed):
        with self.lock:
            self.reserved = max(0, self.reserved - needed)

    def halt(self):
        with self.lock:
            self.stopped = True


def finished_copy(processed, filename, duration, compress):
    """The finished file already in Processed, or None."""
    stem = Path(filename).stem
    names = [filename]
    try:
        names += sorted(
            name for name in os.listdir(processed)
            if name.startswith(stem + " ") and name.lower().endswith(".mkv")
        )
    except OSError:
        pass
    for name in names:
        candidate = processed / name
        if not candidate.is_file():
            continue
        try:
            info = probe(candidate)
        except RuntimeError:
            continue
        existing = duration_of(info)
        if not duration or existing <= 0:
            continue
        if abs(existing - duration) > max(5.0, duration * 0.02):
            continue
        if already_done(info, candidate, compress):
            return candidate
    return None


def move_aside(source, destination):
    """Rename onto the same drive. A copy would leave the duplicate behind."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(source, destination)
    except OSError:
        shutil.move(str(source), str(destination))
    if source.exists() or not destination.exists():
        raise RuntimeError("could not move the finished file")


def set_aside(source, root, processed, movies, compress, dry_run):
    """Move a movie that needs no work. Returns skip, or None to process it."""
    if is_open(source):
        say(f"SKIP busy {source.name}")
        return "busy"
    try:
        info = probe(source)
    except RuntimeError:
        return None
    if not streams(info, "video") or not streams(info, "audio"):
        return None
    if not already_done(info, source, compress):
        return None
    filename = movie_name(source, root)
    duration = duration_of(info)
    match = compressed_match if compress else None
    # A short finished file can sit under the size floor used for a new write.
    # If Processed already has this movie, do not move a second copy beside it.
    held = finished_copy(processed, filename, duration, compress)
    destination = held if held is not None else unique_destination(processed, filename, duration, match)
    try:
        if destination.exists():
            # Processed already has this movie. Drop the extra copy.
            say(f"SKIP done {destination.name}")
            log(f"Already in Processed {source.name}")
            if not dry_run:
                try:
                    cleanup(source, root, movies)
                except Exception as exc:
                    log(f"Could not remove the extra copy ({exc})")
            return "skip"
        say(f"MOVE {destination.name}")
        log(f"Moving {source.name}")
        if not dry_run:
            move_aside(source, destination)
            # The file is already in Processed. Clear the folder it left.
            try:
                cleanup(source, root, movies)
            except Exception as exc:
                log(f"Could not clear the old folder ({exc})")
        return "skip"
    finally:
        release_claim(destination)


def prescan(root, processed, movies, compress, dry_run):
    """Move every movie that is already done, before any encode starts."""
    remaining = []
    moved = 0
    say("PHASE Checking which movies are already done")
    for source in movies:
        try:
            result = set_aside(source, root, processed, movies, compress, dry_run)
        except Exception as exc:
            log(f"Could not move {source.name} ({exc})")
            remaining.append(source)
            continue
        if result == "skip":
            moved += 1
        elif result == "busy":
            remaining.append(source)
        else:
            remaining.append(source)
    log(f"Moved {moved} already done")
    log(f"{len(remaining)} still need work")
    say(f"PHASE {moved} moved, {len(remaining)} left to process")
    return remaining, moved


def process_one(source, root, processed, dry_run, movies, batch, compress=False, space=None, keep=False):
    _job.source = str(source)
    claimed = None
    reserved = 0
    temporary = None
    try:
        if is_open(source):
            say(f"SKIP busy {source.name}")
            return "busy"
        info = probe(source)
        audios = streams(info, "audio")
        if not streams(info, "video") or not audios:
            report_fail(batch, source.name, "no picture or audio")
            return "fail"
        if already_done(info, source, compress):
            # The prescan moves these first. A file that was busy then is moved now.
            result = set_aside(source, root, processed, movies, compress, dry_run)
            if result == "skip":
                size = 0
                batch.finish(size, source)
                return "skip"
            if result == "busy":
                return "busy"
        if compress:
            width, height = picture_size(info)
            if picture_matches_output(info, source):
                log(f"Picture {width}x{height} stays")
            elif leave_picture(info, source):
                log(f"Picture {width}x{height} stays (a new encode would not shrink it enough)")
            else:
                log(f"Picture {width}x{height} needs compress")
        filename = movie_name(source, root)
        duration = duration_of(info)
        if compress:
            destination = unique_destination(processed, filename, duration, compressed_match)
        else:
            destination = unique_destination(processed, filename, duration)
        if destination.exists() and destination.parent == processed:
            say(f"SKIP done {destination.name}")
            size = source.stat().st_size if source.exists() else 0
            if not dry_run and not keep:
                remove_original(source, root, movies)
            batch.finish(size, source)
            return "skip"
        claimed = destination
        say(f"NAME {destination.name}")
        if dry_run:
            return "dry"
        if compress:
            needed = int(TARGET_BYTES * (max(duration, 1.0) / STANDARD_SECONDS)) + 1024**3
        else:
            needed = source.stat().st_size + 2 * 1024**3
        if space is None:
            free = shutil.disk_usage(processed).free
            if free < needed:
                return "fatal"
        else:
            got = space.take(needed)
            if got != "ok":
                return got
            reserved = needed
        primary = next((stream for stream in audios if (stream.get("disposition") or {}).get("default") == 1), audios[0])
        channels = int(primary.get("channels") or 2)
        file_size = source.stat().st_size
        movie_label = source.parent.name if source.parent != root else source.stem
        batch.bind(source, movie_label, file_size)
        timeout = file_timeout(source)
        if compress:
            # Two passes need a longer leash than one hardware encode.
            timeout = max(timeout, int(duration * 10), 1800)
        kept = existing_boost(info) if compress else None
        if kept is not None:
            show_phase("Keeping the boosted track", batch)
            reading = {"_copy_boost": kept["index"]}
        else:
            try:
                reading = measure(
                    source,
                    primary["index"],
                    channels,
                    timeout,
                    duration,
                    batch,
                    file_size,
                    primary.get("codec_name") or "",
                    0.12 if compress else 0.35,
                )
            except RuntimeError as exc:
                if "timed out" in str(exc).lower():
                    raise
                show_phase("using a simpler loudness pass", batch)
                reading = {"_plain": True, "_prefix": downmix_prefix(channels)}
            else:
                say(f"LEVEL {float(reading['input_i']):.1f}")
        temporary = work_file(processed, source)
        try:
            if compress:
                encode_compressed(source, info, reading, temporary, timeout, root, batch, file_size)
            else:
                encode(source, info, reading, temporary, timeout, root, batch, file_size)
            output_ok(info, temporary, compress, source)
            os.replace(temporary, destination)
            # The finished file is the claim now. Release it before the next movie looks.
            release_claim(claimed)
            claimed = None
            if not keep:
                remove_original(source, root, movies)
            batch.finish(file_size, source)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        say(f"OK {destination.name}")
        return "ok"
    finally:
        _job.source = None
        batch.drop(source)
        if reserved and space is not None:
            space.release(reserved)
        release_claim(claimed)


def run_batch(root, processed, movies, dry_run, compress, keep=False, jobs=1):
    if compress:
        say("MODE compress")
        if FRAME_H == 1080:
            log("1080p, 4 GB per 100 min")
        else:
            log("720p, 2 GB per 100 min")
        if STRIP_AUDIO:
            log("Keeping only the boosted stereo track")
        else:
            log("Keeping the other audio tracks")
    say(f"COUNT {len(movies)}")
    movies, moved = prescan(root, processed, movies, compress, dry_run)
    if not movies:
        if not dry_run:
            clear_working(processed)
        say(f"DONE boosted=0 skipped={moved} failed=0 busy=0")
        return 0
    # One, two, or three at a time, as the window asked.
    slots = 1 if dry_run else max(1, min(int(jobs), len(movies), 3))
    batch = Batch(movies, slots)
    space = None if dry_run else DiskReserve(processed)
    if keep:
        log("Keeping the original files")
    if slots > 1:
        log(f"Up to {slots} movies at once")
        say(f"PHASE Up to {slots} movies at once")
    counts = {"ok": 0, "skip": moved, "fail": 0, "busy": 0, "dry": 0}
    total = len(movies)
    fatal = threading.Event()
    counts_lock = threading.Lock()

    def one(index, source):
        label = source.parent.name if source.parent != root else source.name
        if slots == 1:
            say(f"ITEM {index} {total} {label}")
            log(str(source))
            batch.begin(index)
        else:
            log(f"{index} of {total}  {label}")
            log(str(source))
        try:
            return process_one(source, root, processed, dry_run, movies, batch, compress, space, keep)
        except Exception as exc:
            text = str(exc).lower()
            if "not enough free space" in text or "no space left" in text:
                log("Not enough free space")
                detail = getattr(exc, "detail", None) or str(exc)
                if detail.strip():
                    log_detail(detail)
                return "fatal"
            report_fail(batch, source.name, exc)
            detail = getattr(exc, "detail", None) or str(exc)
            if detail.strip() and detail.strip() != short_error(exc).strip():
                log_detail(detail)
            return "fail"

    def note(result):
        if result in {"fatal", "stopped"}:
            fatal.set()
            if space is not None:
                space.halt()
            return False
        with counts_lock:
            counts[result] = counts.get(result, 0) + 1
        return True

    if slots == 1:
        for index, source in enumerate(movies, start=1):
            if not note(one(index, source)):
                say("FATAL not enough free space")
                return 1
    else:
        pending = list(enumerate(movies, start=1))
        cursor = 0
        cursor_lock = threading.Lock()

        def worker():
            nonlocal cursor
            while not fatal.is_set():
                with cursor_lock:
                    if cursor >= len(pending):
                        return
                    item = pending[cursor]
                    cursor += 1
                try:
                    result = one(*item)
                except Exception as exc:
                    report_fail(batch, item[1].name, exc)
                    result = "fail"
                if not note(result):
                    return

        threads = [threading.Thread(target=worker, name=f"audioboost-{number}") for number in range(slots)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if fatal.is_set():
            say("FATAL not enough free space")
            return 1
    if not dry_run:
        if not keep and counts["fail"] == 0 and counts["busy"] == 0:
            sweep_leftovers(root)
        clear_working(processed)
    say(
        "DONE boosted={ok} skipped={skip} failed={fail} busy={busy}".format(
            ok=counts["ok"],
            skip=counts["skip"],
            fail=counts["fail"],
            busy=counts["busy"],
        )
    )
    return 0 if counts["fail"] == 0 else 2


def parse_args(argv):
    dry_run = False
    compress = False
    keep = False
    hd = False
    keep_audio = False
    jobs = 1
    args = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--dry-run":
            dry_run = True
        elif arg == "--compress":
            compress = True
        elif arg == "--1080":
            hd = True
        elif arg == "--keep-audio":
            keep_audio = True
        elif arg == "--keep":
            keep = True
        elif arg == "--jobs" and index + 1 < len(argv):
            index += 1
            try:
                jobs = max(1, min(int(argv[index]), 3))
            except ValueError:
                jobs = 1
        else:
            args.append(arg)
        index += 1
    return dry_run, compress, keep, jobs, hd, keep_audio, args


def main():
    dry_run, compress, keep, jobs, hd, keep_audio, args = parse_args(sys.argv[1:])
    set_picture_mode(bool(compress and hd))
    global STRIP_AUDIO
    STRIP_AUDIO = not (compress and keep_audio)
    if len(args) != 1:
        say("FAIL drop one folder")
        return 2
    root = Path(args[0]).expanduser().resolve()
    if not root.is_dir():
        say("FAIL that is not a folder")
        return 2
    if root.name.lower() == "processed":
        say("FAIL skip the Processed folder")
        return 2
    if not Path(FFMPEG).is_file():
        say("FAIL encoder tools are missing from the app")
        return 2
    processed = root.parent / "Processed"
    if not dry_run:
        processed.mkdir(exist_ok=True)
        open_log(processed, root, compress)
        clear_working(processed)
    try:
        movies = scan(root)
        return run_batch(root, processed, movies, dry_run, compress, keep, jobs)
    finally:
        close_log()


if __name__ == "__main__":
    sys.exit(main())
