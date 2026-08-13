# Clone Hero Song Volume Normalizer

Evens out the volume across your whole Clone Hero `Songs` library so quiet
charts get louder and blaring ones get turned down a bit, instead of you
riding the volume knob between songs.

## Why not just use [Clysop/Normalizer-for-Clone-Hero](https://github.com/Clysop/Normalizer-for-Clone-Hero)?

That project is a good idea but it's old and no longer runs. The concrete
problems, found by reading its source:

- It calls Python's built-in `audioop` module directly. That module was
  **removed from Python entirely in 3.13**, so on any modern Python install
  the program fails immediately with an import error.
- It locates FFmpeg with hardcoded, Windows-only, backslash string splitting
  (`sys.path[0].rpartition('\\')[0]`). If that assumption doesn't hold for
  where it's run from, FFmpeg silently isn't found, every song fails to
  load, and nothing gets processed - with no clear error explaining why.
- It measures loudness as flat RMS in dBFS (via manual `audioop` math). That
  doesn't match how loud something actually sounds to a person nearly as
  well as proper loudness metering does, and its mono/stereo mixing math is
  the source of the "some tracks got sped up / crashed on this song" bugs
  in its issue tracker.
- It only normalizes a fixed filename list, so it misses files like
  `bass.ogg` and `preview.ogg` (filed as [issue #5](https://github.com/Clysop/Normalizer-for-Clone-Hero/issues/5)).

This script fixes all of that by handing loudness measurement and gain
application to FFmpeg's own `loudnorm` filter (the standard EBU R128
loudness normalizer used by broadcasters and streaming platforms), using
only cross-platform path handling, and normalizing every audio file it
finds in a song folder.

## What it does

1. Copies your entire `Songs` folder to `Songs_Backup` right next to it, so
   your originals are always safe. (Skipped if `Songs_Backup` already
   exists from a previous run.)
2. Walks every folder under `Songs` and finds the ones that are actual
   songs (they contain a `notes.chart` or `notes.mid`).
3. For each audio file in a song folder (`song.ogg`, `guitar.ogg`,
   `drums.ogg`, `vocals.ogg`, `crowd.ogg`, `preview.ogg`, `.mp3`, `.opus`,
   `.wav`, `.flac`, etc.), measures its loudness and, if it's off target,
   re-encodes it to `-14 LUFS` (configurable) with a `-1 dBTP` true-peak
   ceiling so nothing clips.
4. Skips files that are already close enough to the target, and remembers
   what it's already done in `normalizer_cache.json`, so re-running the
   tool after adding new songs only processes the new ones.
5. Processes songs in parallel across your CPU cores.

## Setup

You need:

1. **Python 3.8+** - https://www.python.org/downloads/ (check "Add
   python.exe to PATH" during install on Windows).
2. **FFmpeg** - either:
   - Install it so it's on your PATH (Windows: `winget install ffmpeg`,
     macOS: `brew install ffmpeg`, Linux: your package manager), **or**
   - Download a build from https://ffmpeg.org/download.html and drop
     `ffmpeg.exe` and `ffprobe.exe` into a folder named `ffmpeg` placed
     next to `normalizer.py`.

## Usage

1. Put `normalizer.py` (and `run_normalizer.bat` on Windows) in your Clone
   Hero folder - the one that directly contains the `Songs` folder.
2. Windows: double-click `run_normalizer.bat`.
   Mac/Linux: run `python3 normalizer.py` from that folder.
3. Let it finish (progress prints per song; large libraries can take a
   while the first time - re-runs are much faster thanks to the cache).
4. Rescan your songs in Clone Hero afterwards ("updating charts" for a bit
   is normal).

To give this to a friend: just send them the whole folder (`normalizer.py`,
`run_normalizer.bat`, this README) and point them at the Setup steps above.
They place it in their Clone Hero folder and run it - no code changes
needed.

### Options

```
python normalizer.py --dry-run          # report loudness only, change nothing
python normalizer.py --target -12       # louder target (default -14 LUFS)
python normalizer.py --workers 4        # limit parallel jobs
python normalizer.py --songs "D:\Clone Hero\Songs"   # library isn't next to the script
python normalizer.py --no-backup        # skip the safety copy (not recommended)
```

Run `python normalizer.py --help` for the full list.

## Undoing it

Delete your (normalized) `Songs` folder and rename `Songs_Backup` back to
`Songs`.
