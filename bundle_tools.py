#!/usr/bin/env python3
"""Copy ffmpeg, the codecs it links, and a private Python into vendor/tools.

The app build picks that folder up, so another Mac does not need Homebrew.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "vendor" / "tools"
BIN = TOOLS / "bin"
LIB = TOOLS / "lib"
PYTHON = TOOLS / "python"
CACHE = ROOT / "vendor" / "cache"
FFMPEG_SRC = ROOT / "vendor" / "ffmpeg-install" / "bin" / "ffmpeg"
FFPROBE_SRC = ROOT / "vendor" / "ffmpeg-install" / "bin" / "ffprobe"
PYTHON_TAG_URL = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest"
NEEDED = ("hevc_videotoolbox", "libx265", "h264_videotoolbox", "libx264", "aac_at", "aac")


def run(cmd, **kwargs):
    return subprocess.run(cmd, check=True, text=True, **kwargs)


def mach_entries(path):
    out = subprocess.check_output(["otool", "-L", str(path)], text=True)
    entries = []
    marker = " (compatibility version "
    for line in out.splitlines()[1:]:
        line = line.strip()
        if marker not in line:
            continue
        entries.append(line.split(marker, 1)[0])
    return entries


def system_dep(dep):
    return dep.startswith(("/usr/lib/", "/System/"))


def bundled_dep(dep, owner):
    """Real library path when this dependency has to travel inside the app."""
    if system_dep(dep):
        return None
    if dep.startswith("@rpath/") or dep.startswith("@loader_path/"):
        name = Path(dep).name
        folders = [Path(owner).resolve().parent, Path("/opt/homebrew/lib"), Path("/usr/local/lib")]
        for folder in folders:
            candidate = folder / name
            if candidate.exists():
                return str(candidate.resolve())
        return None
    if dep.startswith("@"):
        return None
    real = Path(dep).resolve()
    if real.is_file():
        return str(real)
    return None


def collect(starts):
    files = {}
    queue = [str(path.resolve()) for path in starts]
    while queue:
        path = queue.pop()
        if path in files or not os.path.isfile(path):
            continue
        entries = mach_entries(path)
        files[path] = entries
        for dep in entries:
            real = bundled_dep(dep, path)
            if real:
                queue.append(real)
    return files


def unresolved_deps(starts):
    """Libraries the private ffmpeg still points at that are not on this Mac."""
    missing = []
    seen = set()
    queue = [str(path.resolve()) for path in starts if path.is_file()]
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        if not os.path.isfile(path):
            missing.append(path)
            seen.add(path)
            continue
        seen.add(path)
        for dep in mach_entries(path):
            if system_dep(dep) or dep.startswith("@"):
                continue
            real = bundled_dep(dep, path)
            if real:
                queue.append(real)
            elif dep not in seen:
                missing.append(dep)
                seen.add(dep)
    return missing


def bundle_ffmpeg():
    if not FFMPEG_SRC.is_file() or not FFPROBE_SRC.is_file():
        raise SystemExit("vendor/ffmpeg-install is missing. Build the private ffmpeg before the app.")
    missing = unresolved_deps([FFMPEG_SRC, FFPROBE_SRC])
    if missing:
        # Rebundling would delete the working copy and write one that cannot start.
        shown = "\n".join(missing[:8])
        raise SystemExit(
            "Leaving the bundled ffmpeg alone. The private build points at libraries that are not installed:\n"
            + shown
        )
    if BIN.exists():
        shutil.rmtree(BIN)
    if LIB.exists():
        shutil.rmtree(LIB)
    BIN.mkdir(parents=True)
    LIB.mkdir(parents=True)
    files = collect([FFMPEG_SRC, FFPROBE_SRC])
    names = {}
    for real in files:
        name = Path(real).name
        if name in names and names[name] != real:
            raise SystemExit(f"two libraries share the name {name}")
        names[name] = real
    bins = {str(FFMPEG_SRC.resolve()), str(FFPROBE_SRC.resolve())}
    placed = {}
    for real in files:
        name = Path(real).name
        dest = BIN / ("ffmpeg" if real == str(FFMPEG_SRC.resolve()) else "ffprobe" if real == str(FFPROBE_SRC.resolve()) else name)
        if real in bins:
            dest = BIN / ("ffmpeg" if real == str(FFMPEG_SRC.resolve()) else "ffprobe")
        else:
            dest = LIB / name
        shutil.copy2(real, dest)
        os.chmod(dest, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        subprocess.run(["codesign", "--remove-signature", str(dest)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        placed[real] = dest
    for real, dest in placed.items():
        entries = files[real]
        is_bin = real in bins
        if not is_bin and entries:
            run(["install_name_tool", "-id", f"@loader_path/{dest.name}", str(dest)])
            entries = entries[1:]
        for dep in entries:
            found = bundled_dep(dep, real)
            if not found:
                continue
            lib_name = Path(found).name
            new = f"@loader_path/../lib/{lib_name}" if is_bin else f"@loader_path/{lib_name}"
            run(["install_name_tool", "-change", dep, new, str(dest)])
        run(["codesign", "--force", "--sign", "-", str(dest)])
    print(f"Bundled ffmpeg libraries: {len(placed) - 2}")


def python_asset():
    raw = subprocess.check_output(
        ["curl", "-fsSL", "-H", "User-Agent: AudioBoost", "-H", "Accept: application/vnd.github+json", PYTHON_TAG_URL],
        text=True,
    )
    release = json.loads(raw)
    matches = []
    for asset in release.get("assets", []):
        name = asset.get("name") or ""
        if (
            name.startswith("cpython-3.12.")
            and "aarch64-apple-darwin-install_only" in name
            and name.endswith(".tar.gz")
            and "freethreaded" not in name
            and "debug" not in name
        ):
            matches.append((name, asset["browser_download_url"]))
    if not matches:
        raise SystemExit("could not find a macOS Python build to put in the app")
    matches.sort(key=lambda item: (0 if "stripped" in item[0] else 1, item[0]))
    name, url = matches[0]
    return url, name


def bundle_python():
    if (PYTHON / "bin" / "python3").is_file():
        probe = subprocess.run(
            [str(PYTHON / "bin" / "python3"), "-c", "import sqlite3, ssl, json"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if probe.returncode == 0:
            print("Private Python is already in vendor/tools")
            return
    url, name = python_asset()
    CACHE.mkdir(parents=True, exist_ok=True)
    archive = CACHE / name
    if not archive.is_file() or archive.stat().st_size < 1_000_000:
        print(f"Downloading {name}")
        run(["curl", "-fL", "--retry", "3", "-o", str(archive), url])
    if PYTHON.exists():
        shutil.rmtree(PYTHON)
    TOOLS.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as packed:
        packed.extractall(TOOLS)
    python = PYTHON / "bin" / "python3"
    if not python.is_file():
        raise SystemExit("the Python archive did not contain python/bin/python3")
    print(f"Bundled {python}")


def check():
    env = {"PATH": "/usr/bin:/bin:/usr/sbin", "HOME": os.environ.get("HOME", ""), "TMPDIR": os.environ.get("TMPDIR", "/tmp")}
    proc = subprocess.run(
        [str(BIN / "ffmpeg"), "-hide_banner", "-encoders"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise SystemExit(proc.stdout[-500:])
    missing = [name for name in NEEDED if name not in proc.stdout]
    if missing:
        raise SystemExit("bundled ffmpeg is missing " + ", ".join(missing))
    filt = subprocess.run(
        [str(BIN / "ffmpeg"), "-hide_banner", "-h", "filter=aresample"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    if "soxr" not in (filt.stdout or "").lower():
        raise SystemExit("bundled ffmpeg is missing the Soxr resampler")
    filters = subprocess.run(
        [str(BIN / "ffmpeg"), "-hide_banner", "-filters"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    if "zscale" not in (filters.stdout or "").split():
        raise SystemExit("bundled ffmpeg is missing the zimg scaler")
    if "subtitles" not in (filters.stdout or "").split():
        raise SystemExit("bundled ffmpeg cannot draw a subtitle onto the picture")
    linked_paths = [BIN / "ffmpeg", BIN / "ffprobe", *sorted(LIB.glob("*.dylib"))]
    for path in linked_paths:
        linked = subprocess.check_output(["otool", "-L", str(path)], text=True)
        if "/opt/homebrew" in linked or "/usr/local/" in linked or "Cellar" in linked:
            raise SystemExit(f"{path.name} still points outside the app")
    print("Bundled encoders: " + ", ".join(NEEDED) + ", soxr, zscale")


def main():
    bundle_ffmpeg()
    bundle_python()
    check()


if __name__ == "__main__":
    sys.exit(main())
