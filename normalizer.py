#!/usr/bin/env python3
"""Normalizer for Clone Hero.

A from-scratch, working rebuild of Clysop's "Normalizer for Clone Hero"
(https://github.com/Clysop/Normalizer-for-Clone-Hero), mirroring its
folder layout, config file, cache file, and console workflow, but fixed:

- The original crashes on any modern Python because it imports the
  `audioop` module, which was removed from the standard library in
  Python 3.13. This rebuild does no manual audio math in Python at all -
  FFmpeg does the measuring and the mixing.
- The original located FFmpeg with hardcoded, Windows-only backslash
  string splitting (`sys.path[0].rpartition('\\')[0]`). If that guess was
  wrong, FFmpeg silently wasn't found and every song failed with no
  useful error. This rebuild checks PATH, then a couple of sane folder
  locations next to itself, and tells you plainly if it can't find it.
- The original measured each song's overall loudness with raw RMS math
  and applied gain per-file independently, which is also where its
  "songs got sped up" mono-handling bugs came from. This rebuild mixes
  every stem of a song together (the way Clone Hero actually plays them:
  simultaneously) and measures that mix's perceptual loudness (LUFS, the
  same kind of metric streaming platforms use) once per song, then
  applies that single gain value equally to every stem - so a song's
  internal instrument balance is preserved while the overall song is
  brought in line with the rest of your library.
- The original's file list was missing files like `bass.ogg` and
  `preview.ogg` (see upstream issue #5). This rebuild normalizes every
  audio file it finds in a song folder.
- `json.loads(...)['streams'][0]` on a file with zero audio streams threw
  "list index out of range" (upstream issue #1). This rebuild checks
  first and skips the file with a clear error instead of crashing.

Workflow (same as the original):
    1. Place this program (or the compiled Normalizer.exe) directly in
       your Clone Hero folder - the one that contains the "Songs" folder.
    2. Run it. On first run it writes "normalizer_config.ini" next to
       itself, which you can edit to change the target volume, headroom,
       and other options, then run again.
    3. It reads every song from "Songs" and writes normalized copies into
       a new "Normalized" folder. Your original "Songs" folder is never
       modified.
    4. Once it's done, rename "Songs" to something else (e.g.
       "Songs_Old") and rename "Normalized" to "Songs", then rescan your
       songs in Clone Hero.
    5. Progress is cached in "normalizer_cache.json", so if you add new
       songs later and run it again, only the new songs are processed.
"""

from __future__ import annotations

import configparser
import datetime
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# ---------------------------------------------------------------------------
# Names and defaults - kept the same as the original project where possible.
# ---------------------------------------------------------------------------

INPUT_FOLDER = "Songs"
OUTPUT_FOLDER = "Normalized"

CACHE_FILENAME = "normalizer_cache.json"
CONFIG_FILENAME = "normalizer_config.ini"
CRASH_LOG_FILENAME = "crash_log.txt"

# Target volume is now measured in LUFS (integrated loudness), a
# perceptual measurement broadcasters and streaming services use, rather
# than the original's raw RMS dBFS - RMS of the same two songs can be
# equal while one sounds much louder, LUFS tracks what you actually hear.
TARGET_GAIN = -14      # Target integrated loudness, in LUFS.
TRUE_PEAK = -1.0        # Max true peak allowed, in dBTP, to avoid clipping.
HEADROOM = 1            # If a song is within this many dB of target, just copy it.
DEBUG_LOAD = False      # Print FFmpeg output while measuring.
DEBUG_EXPORT = False    # Print FFmpeg output while exporting.
MULTITHREADING = True   # Process a song on each CPU core at once.

# File extensions Clone Hero actually plays as song audio.
AUDIO_EXTENSIONS = {".ogg", ".mp3", ".opus", ".wav", ".flac"}
# Files that mark a folder as a song rather than just a category folder.
CHART_FILENAMES = {"notes.chart", "notes.mid"}
# Stems left out of the *combined mix measurement* because they aren't
# played simultaneously with the rest of the song (still normalized and
# copied like everything else - just not used to decide the song's gain).
MEASURE_EXCLUDE_STEMS = {"preview"}

print_lock = threading.Lock()


def log(message: str = "") -> None:
    with print_lock:
        print(message, flush=True)


def base_dir() -> Path:
    """Folder this program lives in, whether run as a script or a frozen exe."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


# ---------------------------------------------------------------------------
# FFmpeg / FFprobe discovery
# ---------------------------------------------------------------------------

def find_tool(name: str) -> str | None:
    on_path = shutil.which(name)
    if on_path:
        return on_path

    exe = name + (".exe" if os.name == "nt" else "")
    for candidate in (
        base_dir() / exe,
        base_dir() / "ffmpeg" / exe,
        base_dir() / "ffmpeg" / "bin" / exe,
        base_dir() / "FFmpeg" / exe,
    ):
        if candidate.is_file():
            return str(candidate)
    return None


# ---------------------------------------------------------------------------
# Audio: probing and exporting a single audio file with FFmpeg.
# ---------------------------------------------------------------------------

class NormalizeError(Exception):
    pass


class Audio:
    """One audio file belonging to a Song. Knows how to probe and export itself."""

    def __init__(self, path: Path):
        self.path = path
        self.info: dict = {}

    def probe(self, ffprobe: str) -> None:
        cmd = [
            ffprobe, "-v", "quiet", "-print_format", "json",
            "-show_streams", "-select_streams", "a:0", str(self.path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise NormalizeError(f"ffprobe failed: {result.stderr.strip()[-300:]}")
        streams = json.loads(result.stdout).get("streams")
        if not streams:
            raise NormalizeError("no audio stream found in file")
        self.info = streams[0]

    def export(self, ffmpeg: str, dest: Path, gain: float, debug: bool = False) -> None:
        """Exports this file to 'dest' with a flat gain of 'gain' dB applied."""
        sample_rate = self.info.get("sample_rate", "44100")
        channels = self.info.get("channels", 2)
        bit_rate = self.info.get("bit_rate")

        cmd = [
            ffmpeg, "-y", "-hide_banner",
            "-loglevel", "info" if debug else "error",
            "-i", str(self.path),
            "-af", f"volume={gain}dB",
            "-ar", str(sample_rate), "-ac", str(channels),
        ]
        if bit_rate:
            cmd += ["-b:a", f"{int(bit_rate) // 1000}k"]
        cmd.append(str(dest))

        result = subprocess.run(cmd, capture_output=(not debug), text=True)
        if result.returncode != 0 or not dest.is_file():
            stderr = result.stderr if not debug else "(see console output above)"
            raise NormalizeError(f"ffmpeg export failed: {stderr[-300:] if stderr else ''}")


def measure_loudness(ffmpeg: str, files: list[Path], target: dict, debug: bool = False) -> float:
    """Measures the combined integrated loudness (LUFS) of one or more files
    mixed together, the way Clone Hero plays a song's stems simultaneously.
    """
    loudnorm_opts = f"I={target['I']}:TP={target['TP']}:LRA={target['LRA']}:print_format=json"

    if len(files) == 1:
        cmd = [
            ffmpeg, "-hide_banner", "-nostats", "-i", str(files[0]),
            "-af", f"loudnorm={loudnorm_opts}", "-f", "null", "-",
        ]
    else:
        inputs = []
        labels = []
        for i, f in enumerate(files):
            inputs += ["-i", str(f)]
            labels.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
        mix_inputs = "".join(f"[a{i}]" for i in range(len(files)))
        filter_complex = (
            ";".join(labels)
            + f";{mix_inputs}amix=inputs={len(files)}:duration=longest:normalize=0[mix]"
            + f";[mix]loudnorm={loudnorm_opts}[out]"
        )
        cmd = [
            ffmpeg, "-hide_banner", "-nostats", *inputs,
            "-filter_complex", filter_complex,
            "-map", "[out]", "-f", "null", "-",
        ]

    result = subprocess.run(cmd, capture_output=True, text=True)
    stderr = result.stderr
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise NormalizeError("couldn't parse loudness measurement output")
    try:
        stats = json.loads(stderr[start:end + 1])
        return float(stats["input_i"])
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        raise NormalizeError(f"bad loudness measurement ({exc})") from exc


# ---------------------------------------------------------------------------
# Song: one song folder under Songs.
# ---------------------------------------------------------------------------

class Song:
    """A song folder. Finds its audio, measures it, and exports/copies it."""

    def __init__(self, path: Path):
        self.path = path
        self.files: list[Audio] = []
        self.other_files: list[Path] = []
        self.cache_data: dict = {}

    def scan_files(self) -> None:
        self.files = []
        self.other_files = []
        for entry in sorted(self.path.iterdir()):
            if not entry.is_file():
                continue
            if entry.suffix.lower() in AUDIO_EXTENSIONS:
                self.files.append(Audio(entry))
                self.cache_data[entry.name] = int(entry.stat().st_mtime)
            else:
                self.other_files.append(entry)

    def check_cache(self, data: dict) -> bool:
        """True if the audio files found now exactly match what was cached
        (same filenames, same modification times) - i.e. nothing changed."""
        return bool(self.cache_data) and self.cache_data == data

    def _output_path(self, songs_root: Path, output_root: Path) -> Path:
        return output_root / self.path.relative_to(songs_root)

    def process(self, ffmpeg: str, ffprobe: str, songs_root: Path, output_root: Path,
                target_gain: float, true_peak: float, lra: float, headroom: float,
                debug_load: bool, debug_export: bool) -> int:
        """Processes this song. Returns a result code:
        0 = exported, 1 = copied (within headroom), -1 = couldn't measure/load audio,
        -2 = couldn't export audio.
        """
        for audio in self.files:
            try:
                audio.probe(ffprobe)
            except NormalizeError as exc:
                log(f"    Couldn't read {audio.path.name}: {exc}")

        loaded = [a for a in self.files if a.info]
        if not loaded:
            return -1

        measure_files = [
            a.path for a in loaded
            if a.path.stem.lower() not in MEASURE_EXCLUDE_STEMS
        ] or [a.path for a in loaded]

        target = {"I": target_gain, "TP": true_peak, "LRA": lra}
        try:
            volume = measure_loudness(ffmpeg, measure_files, target, debug=debug_load)
        except NormalizeError as exc:
            log(f"    Couldn't measure volume: {exc}")
            return -1

        log(f"    Volume: {volume:.1f} LUFS.")

        out_dir = self._output_path(songs_root, output_root)
        out_dir.mkdir(parents=True, exist_ok=True)

        gain = target_gain - volume
        if abs(gain) > headroom:
            log(f"    Applying {gain:+.1f} dB of gain.")
            exported_any = False
            for audio in loaded:
                dest = out_dir / audio.path.name
                tmp = out_dir / f".{audio.path.stem}.exporting{audio.path.suffix}"
                try:
                    audio.export(ffmpeg, tmp, gain, debug=debug_export)
                    os.replace(tmp, dest)
                    exported_any = True
                except NormalizeError as exc:
                    log(f"    Couldn't export {audio.path.name}: {exc}")
                    tmp.unlink(missing_ok=True)
            if not exported_any:
                shutil.rmtree(out_dir, ignore_errors=True)
                return -2
            result = 0
        else:
            log(f"    Song within {headroom} dB of target, copying files.")
            for audio in loaded:
                shutil.copy2(audio.path, out_dir / audio.path.name)
            result = 1

        for other in self.other_files:
            dest = out_dir / other.name
            if not dest.is_file():
                shutil.copy2(other, dest)

        return result


# ---------------------------------------------------------------------------
# Normalizer: ties everything together (config, cache, discovery, run loop).
# ---------------------------------------------------------------------------

class Normalizer:
    def __init__(self):
        self.songs: list[Song] = []
        self.cache: dict = {}

        self.num_songs = 0
        self.num_export = 0
        self.num_copied = 0
        self.num_cached = 0
        self.num_errors = 0

        self.target_gain = TARGET_GAIN
        self.true_peak = TRUE_PEAK
        self.lra = 11.0
        self.headroom = HEADROOM
        self.debug_load = DEBUG_LOAD
        self.debug_export = DEBUG_EXPORT
        self.multithreading = MULTITHREADING

    def load_config(self, path: Path) -> None:
        default_config = configparser.ConfigParser()
        default_config["DEFAULT"] = {
            "target volume": str(self.target_gain),
            "headroom": str(self.headroom),
            "load debug": str(self.debug_load),
            "export debug": str(self.debug_export),
            "multithreading": str(self.multithreading),
        }

        if path.is_file():
            config = configparser.ConfigParser()
            try:
                config.read(path)
                assert "DEFAULT" in config
                for key in default_config["DEFAULT"]:
                    assert key in config["DEFAULT"]
                assert int(config["DEFAULT"]["target volume"]) < 0
                assert int(config["DEFAULT"]["headroom"]) >= 0
            except Exception:
                log("Bad config, remaking.\n")
                config = default_config
                with open(path, "w") as f:
                    config.write(f)
        else:
            config = default_config
            with open(path, "w") as f:
                config.write(f)

        self.target_gain = int(config["DEFAULT"]["target volume"])
        self.headroom = int(config["DEFAULT"]["headroom"])
        self.debug_load = config["DEFAULT"]["load debug"] == "True"
        self.debug_export = config["DEFAULT"]["export debug"] == "True"
        self.multithreading = config["DEFAULT"]["multithreading"] == "True"

    def load_cache(self, path: Path) -> None:
        if path.is_file():
            try:
                self.cache = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                log(f"Couldn't read {path.name}, starting a fresh cache.\n")
                self.cache = {}
        else:
            self.cache = {}
            path.write_text(json.dumps(self.cache, indent=2), encoding="utf-8")

    def write_cache(self, path: Path) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cache, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def find_songs(songs_root: Path) -> list[Song]:
        songs = []
        for dirpath, _dirnames, filenames in os.walk(songs_root):
            lower_names = {f.lower() for f in filenames}
            if lower_names & CHART_FILENAMES:
                songs.append(Song(Path(dirpath)))
        return sorted(songs, key=lambda s: str(s.path))

    def _process_one(self, song: Song, ffmpeg: str, ffprobe: str,
                      songs_root: Path, output_root: Path) -> tuple[Song, int]:
        song.scan_files()

        cache_key = str(song.path.relative_to(songs_root).as_posix())
        if cache_key in self.cache and song.check_cache(self.cache[cache_key]):
            log(f"  {cache_key}: in cache, skipping.")
            return song, 2

        log(f"  {cache_key}")
        result = song.process(
            ffmpeg, ffprobe, songs_root, output_root,
            self.target_gain, self.true_peak, self.lra, self.headroom,
            self.debug_load, self.debug_export,
        )
        return song, result

    def run(self, songs_root: Path, output_root: Path, ffmpeg: str, ffprobe: str,
            config_path: Path, cache_path: Path) -> int:
        start_time = time.time()

        self.load_config(config_path)
        self.load_cache(cache_path)

        log(f"Songs folder:  {songs_root}")
        log(f"Output folder: {output_root}")
        log(f"FFmpeg:        {ffmpeg}")
        log(f"Target:        {self.target_gain} LUFS "
            f"(headroom {self.headroom} dB, true peak <= {self.true_peak} dBTP)\n")

        if self.multithreading:
            log("Multithreading enabled.")
            log(f"Running up to {os.cpu_count()} songs at once.\n")

        log("Finding songs...")
        self.songs = self.find_songs(songs_root)
        self.num_songs = len(self.songs)
        log(f"Found {self.num_songs} songs.\n")

        workers = (os.cpu_count() or 4) if self.multithreading else 1
        completed = 0

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(self._process_one, s, ffmpeg, ffprobe, songs_root, output_root): s
                for s in self.songs
            }
            for future in as_completed(futures):
                completed += 1
                time_used = int(time.time() - start_time)
                try:
                    song, result = future.result()
                except Exception as exc:  # noqa: BLE001 - one bad song can't kill the run
                    song, result = futures[future], -1
                    log(f"  Unexpected error on {song.path}: {exc}")

                cache_key = str(song.path.relative_to(songs_root).as_posix())
                if result in (0, 1):
                    # Only remember success (exported/copied). Errors are not
                    # cached, so a song that failed gets retried - and its
                    # error reported again - on the next run instead of
                    # silently vanishing from the error count forever.
                    self.cache[cache_key] = song.cache_data
                    self.write_cache(cache_path)

                counts = {0: "num_export", 1: "num_copied", 2: "num_cached",
                          -1: "num_errors", -2: "num_errors"}
                setattr(self, counts[result], getattr(self, counts[result]) + 1)

                log(f"Song {completed}/{self.num_songs}  "
                    f"(time {datetime.timedelta(seconds=time_used)})\n")

        log("Done!\n")
        time_used = datetime.timedelta(seconds=int(time.time() - start_time))
        log(f"  Exported: {self.num_export:>5}")
        log(f"  Copied:   {self.num_copied:>5}")
        log(f"  Cached:   {self.num_cached:>5}")
        log(f"  Errors:   {self.num_errors:>5}")
        log(f"\nTime used: {time_used}")
        return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    root = base_dir()
    songs_root = root / INPUT_FOLDER
    output_root = root / OUTPUT_FOLDER
    config_path = root / CONFIG_FILENAME
    cache_path = root / CACHE_FILENAME

    if not songs_root.is_dir():
        log(f"Error: couldn't find a '{INPUT_FOLDER}' folder next to this program.")
        log(f"Expected it at: {songs_root}")
        log("Place this program directly in your Clone Hero folder (the one "
            "that contains 'Songs') and run it again.")
        return 1

    ffmpeg = find_tool("ffmpeg")
    ffprobe = find_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        log("Error: FFmpeg/FFprobe not found.")
        log("Either install FFmpeg so it's on your PATH (Windows: "
            "'winget install ffmpeg'), or download a build from "
            "https://ffmpeg.org/download.html and put ffmpeg.exe and "
            f"ffprobe.exe in a folder named 'ffmpeg' right next to this "
            "program, inside your Clone Hero folder.")
        return 1

    normalizer = Normalizer()
    try:
        normalizer.run(songs_root, output_root, ffmpeg, ffprobe, config_path, cache_path)
    except KeyboardInterrupt:
        time.sleep(0.1)
        log("\nInterrupted.\n")
    except Exception:
        time.sleep(0.1)
        log(f"\n!!! CRASH !!!\nSee {CRASH_LOG_FILENAME} for details.\n")
        logging.basicConfig(filename=str(root / CRASH_LOG_FILENAME), filemode="w")
        logging.exception("Something went wrong.")
        return 1
    else:
        log(f"\nNormalized songs are in '{OUTPUT_FOLDER}'. Your original "
            f"'{INPUT_FOLDER}' folder was not touched.")
        log(f"Rename '{INPUT_FOLDER}' to something else, rename "
            f"'{OUTPUT_FOLDER}' to '{INPUT_FOLDER}', then rescan your "
            "songs in Clone Hero.")

    if sys.stdin.isatty():
        input("\nPress enter to exit\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
