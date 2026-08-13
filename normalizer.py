#!/usr/bin/env python3
"""Clone Hero Song Volume Normalizer.

Walks a Clone Hero "Songs" library, backs it up, and evens out the loudness
of every song's audio stems (song/guitar/drums/vocals/etc.) using FFmpeg's
EBU R128 loudness normalizer ("loudnorm"). Quiet songs get louder, already
loud songs get turned down a touch, so everything in your library sits at
about the same perceived volume.

Usage:
    python normalizer.py                 # run in the folder that contains "Songs"
    python normalizer.py --songs "D:\Clone Hero\Songs"
    python normalizer.py --target -14 --workers 4
    python normalizer.py --dry-run       # report loudness only, change nothing

Requirements:
    - Python 3.8+
    - FFmpeg + FFprobe, either on PATH, or in a "ffmpeg" folder next to this
      script (ffmpeg/ffmpeg.exe and ffmpeg/ffprobe.exe on Windows).

Safety:
    The entire Songs folder is copied to "Songs_Backup" (next to it) before
    anything is touched. If that backup already exists, it is left alone and
    treated as the safety copy from a previous run - delete it yourself if
    you want a fresh one. Normalization only ever overwrites files inside the
    live Songs folder, never the backup.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# ---------------------------------------------------------------------------
# Defaults - tweak here, or override with command line flags.
# ---------------------------------------------------------------------------

TARGET_LOUDNESS = -14.0    # Integrated loudness target, in LUFS.
TRUE_PEAK = -1.0           # Max true peak, in dBTP (keeps normalized audio from clipping).
LOUDNESS_RANGE = 11.0      # Target loudness range (LRA) for the loudnorm filter.
TOLERANCE = 1.0            # If a file is already within this many LU of target, leave it alone.
CACHE_FILENAME = "normalizer_cache.json"
BACKUP_SUFFIX = "_Backup"

# Audio file extensions Clone Hero actually plays (song/guitar/drums/vocals/
# crowd/preview/etc. all use one of these).
AUDIO_EXTENSIONS = {".ogg", ".mp3", ".opus", ".wav", ".flac"}

# Chart files that mark a folder as an actual song (not just a category folder).
CHART_FILENAMES = {"notes.chart", "notes.mid"}

print_lock = threading.Lock()


def log(message: str) -> None:
    with print_lock:
        print(message, flush=True)


# ---------------------------------------------------------------------------
# FFmpeg / FFprobe discovery
# ---------------------------------------------------------------------------

def find_tool(name: str) -> str | None:
    """Finds an ffmpeg/ffprobe executable on PATH or next to this script."""
    on_path = shutil.which(name)
    if on_path:
        return on_path

    exe = name + (".exe" if os.name == "nt" else "")
    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir / exe,
        script_dir / "ffmpeg" / exe,
        script_dir / "ffmpeg" / "bin" / exe,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    return None


# ---------------------------------------------------------------------------
# Song discovery
# ---------------------------------------------------------------------------

def find_song_dirs(songs_root: Path) -> list[Path]:
    """Finds every folder under songs_root that contains a chart file."""
    song_dirs = []
    for dirpath, _dirnames, filenames in os.walk(songs_root):
        lower_names = {f.lower() for f in filenames}
        if lower_names & CHART_FILENAMES:
            song_dirs.append(Path(dirpath))
    return sorted(song_dirs)


def find_audio_files(song_dir: Path) -> list[Path]:
    return sorted(
        p for p in song_dir.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    )


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

class Cache:
    """Tracks which files are already normalized so re-runs are fast."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.dirty = False
        self.data: dict[str, dict] = {}
        if path.is_file():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                log(f"Warning: couldn't read {path.name}, starting a fresh cache.")
                self.data = {}

    @staticmethod
    def _key(file_path: Path, songs_root: Path) -> str:
        return str(file_path.relative_to(songs_root).as_posix())

    def is_up_to_date(self, file_path: Path, songs_root: Path, settings: dict) -> bool:
        key = self._key(file_path, songs_root)
        entry = self.data.get(key)
        if not entry:
            return False
        try:
            stat = file_path.stat()
        except OSError:
            return False
        return (
            entry.get("size") == stat.st_size
            and entry.get("mtime") == int(stat.st_mtime)
            and entry.get("settings") == settings
        )

    def mark_done(self, file_path: Path, songs_root: Path, settings: dict) -> None:
        key = self._key(file_path, songs_root)
        stat = file_path.stat()
        with self.lock:
            self.data[key] = {
                "size": stat.st_size,
                "mtime": int(stat.st_mtime),
                "settings": settings,
            }
            self.dirty = True

    def save(self) -> None:
        with self.lock:
            if not self.dirty:
                return
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            tmp.replace(self.path)
            self.dirty = False


# ---------------------------------------------------------------------------
# Loudness normalization (two-pass EBU R128 via ffmpeg's loudnorm filter)
# ---------------------------------------------------------------------------

class NormalizeError(Exception):
    pass


def probe_stream(ffprobe: str, file_path: Path) -> dict:
    cmd = [
        ffprobe, "-v", "quiet", "-print_format", "json",
        "-show_streams", "-select_streams", "a:0", str(file_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise NormalizeError(f"ffprobe failed: {result.stderr.strip()}")
    streams = json.loads(result.stdout).get("streams")
    if not streams:
        raise NormalizeError("no audio stream found")
    return streams[0]


def measure_loudness(ffmpeg: str, file_path: Path, target: dict) -> dict:
    """First pass: analyze the file and report its current loudness stats."""
    filt = (
        f"loudnorm=I={target['I']}:TP={target['TP']}:LRA={target['LRA']}"
        ":print_format=json"
    )
    cmd = [
        ffmpeg, "-hide_banner", "-nostats", "-i", str(file_path),
        "-af", filt, "-f", "null", "-",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    stderr = result.stderr
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise NormalizeError("couldn't parse loudnorm analysis output")
    try:
        return json.loads(stderr[start:end + 1])
    except json.JSONDecodeError as exc:
        raise NormalizeError(f"bad loudnorm analysis JSON: {exc}") from exc


def apply_loudnorm(ffmpeg: str, file_path: Path, out_path: Path,
                    target: dict, measured: dict, sample_rate: str,
                    channels: str, bitrate: str | None) -> None:
    """Second pass: apply gain using the stats measured in pass one."""
    filt = (
        f"loudnorm=I={target['I']}:TP={target['TP']}:LRA={target['LRA']}"
        f":measured_I={measured['input_i']}"
        f":measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}"
        f":measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}"
        ":linear=true:print_format=summary"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-nostats", "-i", str(file_path),
        "-af", filt, "-ar", str(sample_rate), "-ac", str(channels),
    ]
    if bitrate:
        cmd += ["-b:a", bitrate]
    cmd.append(str(out_path))

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not out_path.is_file():
        raise NormalizeError(f"ffmpeg export failed: {result.stderr.strip()[-500:]}")


def process_file(ffmpeg: str, ffprobe: str, file_path: Path, songs_root: Path,
                  target: dict, tolerance: float, cache: Cache,
                  dry_run: bool) -> tuple[str, str]:
    """Returns (status, message) where status is one of:
    cached, skipped, normalized, dry-run, error.
    """
    settings = target
    if cache.is_up_to_date(file_path, songs_root, settings):
        return "cached", "already normalized"

    try:
        stream = probe_stream(ffprobe, file_path)
        measured = measure_loudness(ffmpeg, file_path, target)
        current_loudness = float(measured["input_i"])
    except NormalizeError as exc:
        return "error", str(exc)
    except (ValueError, KeyError) as exc:
        return "error", f"couldn't read loudness stats ({exc})"

    diff = target["I"] - current_loudness
    if abs(diff) <= tolerance:
        if not dry_run:
            cache.mark_done(file_path, songs_root, settings)
        return "skipped", f"{current_loudness:.1f} LUFS, already close to target"

    if dry_run:
        return "dry-run", f"{current_loudness:.1f} LUFS -> would apply {diff:+.1f} dB"

    sample_rate = stream.get("sample_rate", "44100")
    channels = stream.get("channels", 2)
    bit_rate = stream.get("bit_rate")
    bitrate = f"{int(bit_rate) // 1000}k" if bit_rate else None

    tmp_path = file_path.with_name(f".{file_path.stem}.normalizing{file_path.suffix}")
    try:
        apply_loudnorm(ffmpeg, file_path, tmp_path, target, measured,
                        sample_rate, channels, bitrate)
        os.replace(tmp_path, file_path)
    except NormalizeError as exc:
        if tmp_path.is_file():
            tmp_path.unlink(missing_ok=True)
        return "error", str(exc)

    cache.mark_done(file_path, songs_root, settings)
    return "normalized", f"{current_loudness:.1f} -> {target['I']:.1f} LUFS ({diff:+.1f} dB)"


# ---------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------

def backup_songs(songs_root: Path) -> Path:
    backup_root = songs_root.parent / f"{songs_root.name}{BACKUP_SUFFIX}"
    if backup_root.exists():
        log(f"Backup already exists at '{backup_root}', leaving it as-is.")
        return backup_root

    log(f"Backing up '{songs_root}' to '{backup_root}' (this can take a while)...")
    shutil.copytree(songs_root, backup_root)
    log("Backup complete.\n")
    return backup_root


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--songs", type=Path, default=None,
                         help="Path to the Clone Hero 'Songs' folder "
                              "(default: ./Songs next to this script)")
    parser.add_argument("--target", type=float, default=TARGET_LOUDNESS,
                         help=f"Target integrated loudness in LUFS (default: {TARGET_LOUDNESS})")
    parser.add_argument("--true-peak", type=float, default=TRUE_PEAK,
                         help=f"Max true peak in dBTP (default: {TRUE_PEAK})")
    parser.add_argument("--lra", type=float, default=LOUDNESS_RANGE,
                         help=f"Target loudness range in LU (default: {LOUDNESS_RANGE})")
    parser.add_argument("--tolerance", type=float, default=TOLERANCE,
                         help=f"Skip files already within this many LU of target (default: {TOLERANCE})")
    parser.add_argument("--workers", type=int, default=os.cpu_count() or 4,
                         help="Number of songs to process in parallel (default: CPU count)")
    parser.add_argument("--no-backup", action="store_true",
                         help="Skip creating/checking the Songs_Backup safety copy (not recommended)")
    parser.add_argument("--dry-run", action="store_true",
                         help="Only report loudness, don't change or back up anything")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    script_dir = Path(__file__).resolve().parent
    songs_root = (args.songs or (script_dir / "Songs")).resolve()

    if not songs_root.is_dir():
        log(f"Error: Songs folder not found at '{songs_root}'.")
        log("Place this script in your Clone Hero folder (the one that "
            "contains 'Songs'), or pass --songs \"path\\to\\Songs\".")
        return 1

    ffmpeg = find_tool("ffmpeg")
    ffprobe = find_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        log("Error: FFmpeg/FFprobe not found.")
        log("Install FFmpeg (e.g. 'winget install ffmpeg' on Windows, or "
            "https://ffmpeg.org/download.html) so it's on your PATH, or "
            "put ffmpeg.exe and ffprobe.exe in a 'ffmpeg' folder next to this script.")
        return 1

    log(f"Songs folder: {songs_root}")
    log(f"FFmpeg:       {ffmpeg}")
    log(f"Target:       {args.target} LUFS (true peak <= {args.true_peak} dBTP)\n")

    if not args.dry_run and not args.no_backup:
        backup_songs(songs_root)
    elif args.no_backup:
        log("Skipping backup (--no-backup was passed).\n")

    log("Scanning for songs...")
    song_dirs = find_song_dirs(songs_root)
    log(f"Found {len(song_dirs)} songs.\n")

    files = []
    for song_dir in song_dirs:
        files.extend(find_audio_files(song_dir))
    log(f"Found {len(files)} audio files to check.\n")

    target = {"I": args.target, "TP": args.true_peak, "LRA": args.lra}
    cache = Cache(songs_root / CACHE_FILENAME)

    counts = {"normalized": 0, "skipped": 0, "cached": 0, "dry-run": 0, "error": 0}
    errors = []
    start_time = time.time()
    completed = 0
    total = len(files)

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {
                pool.submit(process_file, ffmpeg, ffprobe, f, songs_root,
                            target, args.tolerance, cache, args.dry_run): f
                for f in files
            }
            for future in as_completed(futures):
                file_path = futures[future]
                rel = file_path.relative_to(songs_root)
                completed += 1
                try:
                    status, message = future.result()
                except Exception as exc:  # noqa: BLE001 - isolate one bad file from the rest
                    status, message = "error", f"unexpected failure: {exc}"

                counts[status] += 1
                if status == "error":
                    errors.append(f"{rel}: {message}")

                if status in ("normalized", "error", "dry-run"):
                    log(f"[{completed}/{total}] {status.upper():10s} {rel}  ({message})")

                if completed % 20 == 0:
                    cache.save()
    except KeyboardInterrupt:
        log("\nInterrupted, saving progress...")
    finally:
        cache.save()

    elapsed = time.time() - start_time
    log("\nDone." if not args.dry_run else "\nDry run complete, nothing was changed.")
    log(f"  Normalized: {counts['normalized']:>5}")
    log(f"  Skipped (already close to target): {counts['skipped']:>5}")
    log(f"  Already cached from a previous run: {counts['cached']:>5}")
    if args.dry_run:
        log(f"  Would normalize: {counts['dry-run']:>5}")
    log(f"  Errors:     {counts['error']:>5}")
    log(f"  Time: {elapsed:.1f}s")

    if errors:
        log_path = songs_root / "normalizer_errors.log"
        log_path.write_text("\n".join(errors), encoding="utf-8")
        log(f"\n{len(errors)} file(s) had errors and were left untouched. "
            f"Details in '{log_path.name}'.")

    if not args.dry_run and not args.no_backup:
        log("\nYour original files are safely stored in the *_Backup folder.")
    log("\nRemember to rescan your songs in Clone Hero afterwards.")

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
