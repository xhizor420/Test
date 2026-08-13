# Normalizer for Clone Hero (fixed)

Evens out song volume across your Clone Hero library so quiet charts get
louder and loud ones get turned down a bit.

## Download

**Actions** tab (top of this repo) → latest green run → **Artifacts** →
download **`Normalizer-for-Clone-Hero`** → unzip it. You get 3 files:
`Normalizer.exe`, `ffmpeg.exe`, `ffprobe.exe` — everything needed, nothing
else to install.

## Install

Put all 3 files directly in your **Clone Hero folder** — wherever that is
on your PC (doesn't matter if it's from Steam or not), the one that
already has your `Songs` folder in it:

```
Clone Hero\
├── Songs\           <- already exists, your library
├── Normalizer.exe   <- put here
├── ffmpeg.exe        <- put here
└── ffprobe.exe       <- put here
```

## Run

Double-click `Normalizer.exe`. It finds every song inside `Songs`, no
matter how deep it's nested (`Songs\Artist\Album\Song Title\...` works
fine), balances each song's volume, and writes the result into a new
`Normalized` folder next to it. **Your original `Songs` folder is never
touched.**

When it's done: rename `Songs` → `Songs_Old`, rename `Normalized` →
`Songs`, then rescan your songs in Clone Hero.

Run it again later after adding new songs — it remembers what's already
done (`normalizer_cache.json`) and only processes the new ones.

## Settings

First run creates `normalizer_config.ini` next to the exe. Edit it, then
run again:

```ini
target volume = -14   ; louder = less negative, e.g. -11
headroom = 1           ; skip songs already within this many dB
multithreading = True  ; process multiple songs at once
```

## Why not the original Normalizer-for-Clone-Hero?

That tool's exe silently found "0 songs" for some users because it looked
for `Songs` relative to whatever folder Windows happened to launch it
from — not necessarily the folder the exe was actually sitting in — so a
shortcut with a different "Start in" path, or launching it any way other
than a plain double-click, made it search the wrong place with no error.
It also imports Python's `audioop` module, which was removed in Python
3.13, and applied gain per-file instead of to each song's full mix. This
rebuild fixes all three: it always resolves `Songs` from its own exe
location (tested with nested library folders and non-default working
directories), does its audio math entirely in FFmpeg, and computes one
gain per song from all its stems mixed together so the in-song instrument
balance stays intact.

## Building it yourself

```
pip install pyinstaller
pyinstaller --onefile --console --name Normalizer normalizer.py
```

`normalizer.py` also runs directly with `python3 normalizer.py` if you
have Python 3.8+ and FFmpeg on your PATH — no need for the exe.
