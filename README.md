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
| **AudioBoost Compress** | Fits the picture inside a standard 1280×720 frame without stretching it. A movie of 1 hour 40 minutes lands around 2 GB, and a longer movie runs larger. A file that is already small stays small. The picture rate is not raised above the source. |

English subtitles stay selectable and off. Words are drawn on the picture only when the movie is not in English, or when a track is just the translated lines. The compress app does that drawing. The audio app marks the subtitle so the player can turn it on, and leaves the picture untouched.

If a movie already has an AudioBoost track, Compress copies that track as it is and compresses only the picture. The other audio tracks are left out. The loudness pass does not run again.

If the picture is already a 1280×720 HEVC or H.264 frame, and its rate is already at or below the rate Compress would write, that picture is copied. It is not encoded again.

## Install

1. Download `Movie-library-shrink-with-2CH-audio-boost.dmg`.
2. Open it and drag **AudioBoost** and **AudioBoost Compress** to **Applications**.
3. Open the app you want. Drop a movie folder on the window.

Apple Silicon only. macOS 13 or later. The encoder and Python are stored inside the app. Another Mac does not need a separate install.

If macOS says the app is from an unidentified developer, right-click the app, choose Open, then Open again.

## The two checkboxes

**Process 3 at once** starts off. Leave it off while you use the computer. Turn it on when the Mac can spend its time on the folder. Several copies of the audio app were comfortable together. The picture encoder is heavier, so the compress app asks first. With this on, each movie has its own progress bar and its own time left.

**Delete the original files when finished** starts on. After a movie is written, the dropped file is removed. Turn it off to keep the originals.

One bad file does not stop the rest of the folder. A file that still cannot be written is left where it was. Each run rewrites `AudioBoost.log` in the Processed folder. Grab that log when something fails.

## Folders

A folder of movie subfolders, such as `movies/shrek/shrek1`, is one movie per subfolder. The finished files land together in Processed, next to the folder you dropped.

Loose movie files sitting together in one folder are treated as one movie: the largest file is the movie, and cleanup removes that folder when delete-originals is on.

## What is inside

Hardware HEVC writes the compressed picture. If that encoder cannot write a file, the app tries software HEVC, then H.264. The louder track is 256 kbps AAC at 48 kHz.

FFmpeg 9.0.2 is stored inside the app. That build is GPL because it includes x264. Upstream source is at [ffmpeg.org](https://ffmpeg.org/download.html). The window and the processing script in this repository are the app itself.
