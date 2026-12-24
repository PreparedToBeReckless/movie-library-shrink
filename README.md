<p align="center">
  <img src="assets/icon.jpg" alt="Movie library shrink with 2CH audio boost" width="160">
</p>

# Movie library shrink with 2CH audio boost

Drop a folder of movies. Each movie becomes one file in a Processed folder next to it, with a louder stereo track in front.

![Platform](https://img.shields.io/badge/platform-macOS%20Apple%20Silicon-black)
![macOS](https://img.shields.io/badge/macOS-13%2B-black)
![Release](https://img.shields.io/github/v/release/PreparedToBeReckless/movie-library-shrink?label=release)

**[Download the disk image](https://github.com/PreparedToBeReckless/movie-library-shrink/releases/latest)**

The disk image holds two apps. Drag both to Applications.

| App | What it does |
| --- | --- |
| **AudioBoost** | Keeps the picture and the original audio. Adds a louder stereo track and makes that the one that plays. |
| **AudioBoost Compress** | Fills a standard frame without stretching. The default is 1280×720 at about 2 GB per 1 hour 40 minutes. The 1080p choice uses 1920×1080 at about 4 GB for that same length. A 4:3 picture stays full height, with bars on the sides only. A longer movie runs larger. A short or small file is not padded up to the target size. The picture rate is not raised above the source. |

English subtitles stay selectable and off. Words are drawn on the picture only when the movie is not in English, or when a track is just the translated lines. The compress app does that drawing. The audio app marks the subtitle so the player can turn it on, and leaves the picture untouched.

If a movie already has an AudioBoost track, Compress copies that track as it is and compresses only the picture. The loudness pass does not run again. **Strip all audio except boosted stereo** starts on, so the other audio tracks are left out. Turn it off to keep those tracks after the boosted stereo track.

## The picture

Compress writes a 1280×720 frame unless **1080p · 4 GB per 100 min** is on. That choice writes a 1920×1080 frame instead. The picture is scaled until it touches the top and bottom, or the left and right. It is not stretched.

A 4:3 picture fills the height. The black bars are on the sides only, which is how a 4:3 movie sits on a 16:9 screen. A film wider than 16:9 keeps bars on the top and bottom only. A small picture is scaled up to that same frame, so it does not sit as a tiny image in the middle.

The frame size is what lets the bitrate go into the picture. A 4K frame has many more pixels, so the same rate looks worse. The default rate lands a 1 hour 40 minute movie around 2 GB. The 1080p rate lands that same length around 4 GB, which is twice the file and a little more than twice the picture rate, because the audio stays the same. The rate is never raised above the source. A short movie stays smaller than the target.

A real shrink uses two passes of 10-bit HEVC. The first pass finds the dark scenes and the fine detail. The second pass spends the bits there. That is slower than the hardware encoder. Hardware HEVC is the backup when the two-pass encode cannot write the file.

A picture that is already near that rate is copied, even when it is larger than the chosen frame. Encoding it again at almost the same size looks worse and saves almost nothing. A picture that is already the chosen frame, HEVC or H.264, and at or below the rate is copied too. A picture smaller than the chosen frame is scaled up to fill it.

The name AudioBoost only means the louder track was added. Compress still looks at the picture. If the picture is still the original, it is compressed and the louder track is kept.

## Already done

The folder is checked before any movie is encoded. A movie that does not need work is moved into Processed. It is not copied, so the drive does not fill up with a second copy. This move happens even when delete-originals is off. After that pass, the dropped folder holds only the movies that still need a boost or a compress. Those are processed next.

Compress treats a movie as done when the picture is already the compress result, the AudioBoost track is there, and the subtitles are English. With the strip checkbox on, that movie is done only when the AudioBoost track is the only audio. With the checkbox off, the other audio tracks can stay. The audio app treats a movie as done when the AudioBoost track is already there. If Processed already has that movie, the extra copy in the dropped folder is removed.

## Install

1. Download `Movie-library-shrink-with-2CH-audio-boost.dmg`.
2. Open it and drag **AudioBoost** and **AudioBoost Compress** to **Applications**.
3. Open the app you want. Drop a movie folder on the window.

Apple Silicon only. macOS 13 or later. The encoder and Python are stored inside the app. Another Mac does not need a separate install.

If macOS says the app is from an unidentified developer, right-click the app, choose Open, then Open again.

## The checkboxes

**1 at a time**, **2 at a time**, and **3 at a time** choose how many movies run together. Only one of them stays on. **1 at a time** is the starting choice. Use 1 while you need the computer. Use 2 or 3 when the Mac can spend more of itself on the folder. Two or three movies each get their own progress bar.

**1080p · 4 GB per 100 min** starts off. Off is 720p at 2 GB per 100 minutes. On uses the same fit, the same two-pass encode, and the same audio, on a 1920×1080 frame at 4 GB per 100 minutes.

**Strip all audio except boosted stereo** starts on. On keeps only the boosted stereo track. Off keeps the other audio tracks too, after the boosted stereo track, which stays the one that plays.

**Delete the original files when finished** starts on. After a movie is written, the dropped file is removed. Turn it off to keep the originals of movies that were processed. Movies that were already done are still moved into Processed.

One bad file does not stop the rest of the folder. A file that still cannot be written is left where it was. Each run rewrites `AudioBoost.log` in the Processed folder. Grab that log when something fails.

## Folders

A folder of movie subfolders, such as `movies/shrek/shrek1`, is one movie per subfolder. The finished files land together in Processed, next to the folder you dropped.

Movie files sitting loose in the folder you drop are each a movie. A subfolder is one movie: the largest video in it. A movie that is moved or deleted takes its subfolder with it when that folder has no other movie left.

## What is inside

Two-pass 10-bit x265 writes the compressed picture. If that encoder cannot write a file, the app tries hardware HEVC, then H.264. The louder track is 256 kbps AAC at 48 kHz.

FFmpeg 9.0.2 is stored inside the app. That build is GPL because it includes x264. Upstream source is at [ffmpeg.org](https://ffmpeg.org/download.html). The window and the processing script in this repository are the app itself.
