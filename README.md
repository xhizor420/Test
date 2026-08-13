# Normalizer for Clone Hero

Evens out song volume across your Clone Hero library so quiet charts get
louder and loud ones get turned down a bit.

## Install

Put all 3 files directly in your **Clone Hero folder** — wherever that is
on your PC,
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

## Building it yourself

```
pip install pyinstaller
pyinstaller --onefile --console --name Normalizer normalizer.py
```

`normalizer.py` also runs directly with `python3 normalizer.py` if you
have Python 3.8+ and FFmpeg on your PATH — no need for the exe.
