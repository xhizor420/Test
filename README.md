# Normalizer for Clone Hero (fixed)

Evens out the volume across your whole Clone Hero `Songs` library so quiet
charts get louder and blaring ones get turned down a bit, instead of you
riding the volume knob between songs.

This is a working rebuild of [Clysop/Normalizer-for-Clone-Hero](https://github.com/Clysop/Normalizer-for-Clone-Hero),
matching its folder layout, config file, cache file, and workflow, but with
the bugs that make the original crash or silently do nothing fixed. See
[What was actually broken](#what-was-actually-broken-in-the-original) below.

## Get the program

You do **not** need Python installed to use this - it's built into a
standalone `Normalizer.exe`.

1. Open this repo's **Actions** tab on GitHub → click the latest green
   ("Build Normalizer.exe") run → scroll down to **Artifacts** → download
   **`Normalizer-windows-exe`** (a zip). Unzip it - you get `Normalizer.exe`.
2. If you'd rather not use the exe, `normalizer.py` in this repo does the
   same thing and works anywhere Python 3.8+ runs.

## Exactly where to put it

Put `Normalizer.exe` directly inside your **Clone Hero folder** - the same
folder that already has your `Songs` folder in it (on Steam that's usually
`...\Steam\steamapps\common\Clone Hero\`). Don't rename it, don't put it
inside `Songs` itself, and don't put it in a subfolder:

```
Clone Hero\                     <- your Clone Hero install folder
├── Songs\                      <- already exists, this is your library
├── Normalizer.exe              <- put it here, exact name, same level as Songs
└── ffmpeg\                     <- only needed if FFmpeg isn't already installed
    ├── ffmpeg.exe
    └── ffprobe.exe
```

You need FFmpeg for this to work. Either:

- Install it so it's already available system-wide (Windows: open a
  Command Prompt and run `winget install ffmpeg`), **or**
- Download a build from https://www.gyan.dev/ffmpeg/builds/ (the
  "essentials" zip), open it, and copy `ffmpeg.exe` and `ffprobe.exe` out
  of its `bin` folder into a folder named exactly `ffmpeg`, placed next to
  `Normalizer.exe` as shown above.

Then just double-click `Normalizer.exe`.

After it runs once, three more things appear next to it - all created
automatically, you don't need to make these yourself:

```
├── Normalized\                 <- the fixed songs go here
├── normalizer_config.ini       <- settings, edit and re-run to change them
└── normalizer_cache.json       <- tracks what's already done, don't edit
```

## What it does

1. On first run it writes `normalizer_config.ini` next to itself with the
   default settings (see below), and stops so you can edit it if you want.
   Run it again to actually process songs.
2. Finds every song in `Songs` (any folder with a `notes.chart` or
   `notes.mid` in it).
3. For each song, mixes all of its audio stems together (`song`, `guitar`,
   `bass`, `rhythm`, `drums`/`drums_1`-`drums_4`, `vocals`, `keys`,
   `crowd`, whatever's there) - the way Clone Hero actually plays them:
   simultaneously - and measures how loud that combined mix is, in LUFS
   (a perceptual loudness measurement, the same kind of metric streaming
   services use).
4. If the song's overall volume is off target by more than the configured
   headroom, applies **one gain value to every stem in that song
   equally**, so the balance between instruments within the song is
   preserved - only the song's overall loudness changes. If it's already
   close enough, the files are copied over unchanged.
5. Writes the result into a new `Normalized` folder. **Your original
   `Songs` folder is never modified.**
6. Remembers what it already processed in `normalizer_cache.json`, so if
   you add new songs later and run it again, only the new ones are
   processed.

## Finishing up

Once it's done: rename `Songs` to something else (e.g. `Songs_Old`),
rename `Normalized` to `Songs`, then rescan your songs in Clone Hero
("updating charts" for a bit is normal). Your real originals are safely
sitting in `Songs_Old` if you ever want them back.

## Settings (`normalizer_config.ini`)

```ini
[DEFAULT]
target volume = -14
headroom = 1
load debug = False
export debug = False
multithreading = True
```

- **target volume** - target loudness in LUFS. More negative = quieter.
  `-14` is a common streaming-loudness target; try `-11` or `-12` if you
  still want it louder.
- **headroom** - if a song's already within this many dB of the target,
  it's copied instead of re-encoded.
- **load debug** / **export debug** - print FFmpeg's own output while
  measuring/exporting, useful if something's failing and you want to see why.
- **multithreading** - process multiple songs at once (one per CPU core).

Delete `normalizer_cache.json` to force a full re-scan of every song.

## What was actually broken in the original

Read from the original's source directly:

- It imports Python's built-in `audioop` module to do its RMS volume math.
  `audioop` was **removed from the Python standard library in 3.13**, so
  on any current Python install it fails immediately, before touching a
  single song.
- It finds FFmpeg with hardcoded, Windows-only string splitting -
  `sys.path[0].rpartition('\\')[0]`. When that guessed path is wrong,
  every FFmpeg call just silently fails and every song gets skipped with
  "Couldn't load any audio" and no explanation why.
- `json.loads(...)['streams'][0]` on a file with no audio stream (e.g. a
  file FFmpeg can't decode) throws `IndexError: list index out of range` -
  this matches upstream [issue #1](https://github.com/Clysop/Normalizer-for-Clone-Hero/issues/1) exactly.
- It measured and applied gain **per audio file independently** rather
  than to the song's combined mix, so quiet stems like a low backing
  rhythm track could get pushed disproportionately loud relative to the
  rest of the song, throwing off the in-song instrument balance.
- Its fixed filename whitelist skipped `bass.ogg` and `preview.ogg`
  entirely - see upstream [issue #5](https://github.com/Clysop/Normalizer-for-Clone-Hero/issues/5).

This rebuild does none of its own raw audio math in Python - FFmpeg
handles measuring (via its `loudnorm`/EBU R128 filter) and mixing/exporting
directly, file to file. FFmpeg discovery checks your system PATH and a
couple of sane folder locations next to the program instead of guessing
from a hardcoded path split. Every audio file in a song folder gets
normalized using one gain value computed from the whole song's mix.

## Building the exe yourself

The `.github/workflows/build-exe.yml` workflow builds `Normalizer.exe`
automatically (via PyInstaller, on a Windows GitHub Actions runner) on
every push that touches `normalizer.py`, and can also be run manually from
the Actions tab ("Run workflow"). You can also build it locally on Windows
with Python installed:

```
pip install pyinstaller
pyinstaller --onefile --console --name Normalizer normalizer.py
```

The exe will be in `dist\Normalizer.exe`.

## Running it as a Python script instead

If you have Python 3.8+ (no extra pip packages needed) and FFmpeg on your
PATH, `run_normalizer.bat` on Windows double-click-runs `normalizer.py`
for you. On macOS/Linux, run `python3 normalizer.py` from this repo's
folder while it sits next to your `Songs` folder.
