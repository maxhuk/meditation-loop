"""Cut a loopable meditation track from a source audio file.

Cross-correlates a fingerprint from the start of the cut against a window
around the target end to lock in a sample-accurate loop seam, then encodes
to m4a with loudness and codec matched to a reference file.

Usage:
    python3 scripts/cut.py \\
        --input SOURCE.wav \\
        --output OUT.m4a \\
        --start "MM:SS.mmm"

    # Override the reference from the config:
    python3 scripts/cut.py --input ... --output ... --start ... \\
        --reference /path/to/other.m4a

    # Different duration:
    python3 scripts/cut.py --input ... --output ... --start ... --duration-min 20
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from scipy import signal

from _common import fmt_time, load_config, parse_time


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Cut a loopable meditation m4a matched to a reference track."
    )
    p.add_argument("--input", type=Path, required=True, help="Source audio file.")
    p.add_argument("--output", type=Path, required=True, help="Output m4a path.")
    p.add_argument("--start", required=True,
                   help='Start time as "MM:SS.mmm" or "HH:MM:SS.mmm".')
    p.add_argument("--config", type=Path, default=None,
                   help="Path to a TOML config file (default: ../defaults.toml).")
    p.add_argument("--reference", type=Path, default=None,
                   help="Reference audio file. Default: [reference].path from config.")
    p.add_argument("--duration-min", type=float, default=None,
                   help="Approximate cut duration in minutes.")
    p.add_argument("--search-sec", type=float, default=None,
                   help="Cross-correlation search radius (seconds).")
    p.add_argument("--fingerprint-sec", type=float, default=None,
                   help="Fingerprint length for correlation (seconds).")
    p.add_argument("--bitrate", default=None,
                   help='Override AAC bitrate (e.g. "192k").')
    p.add_argument("--sr", type=int, default=None,
                   help="Override output sample rate.")
    p.add_argument("--channels", type=int, default=None,
                   help="Override output channel count.")
    return p.parse_args()


def resolve_settings(args: argparse.Namespace) -> dict:
    cfg = load_config(args.config)
    ref_cfg, cut_cfg, enc_cfg = cfg.get("reference", {}), cfg.get("cut", {}), cfg.get("encode", {})
    scan_cfg = cfg.get("scan", {})

    reference = args.reference or (Path(ref_cfg["path"]) if "path" in ref_cfg else None)
    if reference is None:
        sys.exit("ERROR: no reference path. Pass --reference or set [reference].path in defaults.toml.")

    return {
        "reference":       reference,
        "duration_min":    args.duration_min    if args.duration_min    is not None else scan_cfg.get("window_min",     15.0),
        "search_sec":      args.search_sec      if args.search_sec      is not None else cut_cfg.get("search_sec",      10.0),
        "fingerprint_sec": args.fingerprint_sec if args.fingerprint_sec is not None else cut_cfg.get("fingerprint_sec", 5.0),
        # encode overrides; None / 0 / "" means "probe from reference"
        "bitrate":         args.bitrate         or enc_cfg.get("bitrate")    or None,
        "sample_rate":     args.sr              or enc_cfg.get("sample_rate") or None,
        "channels":        args.channels        or enc_cfg.get("channels")    or None,
        "codec":           enc_cfg.get("codec", "aac"),
    }


def measure_lufs_i(path: Path) -> float:
    """Run ffmpeg ebur128 and return integrated loudness (LUFS-I)."""
    res = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-i", str(path),
         "-af", "ebur128=peak=true", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    m = re.search(r"^\s*I:\s+(-?\d+(?:\.\d+)?)\s+LUFS", res.stderr, re.MULTILINE)
    if not m:
        raise RuntimeError(f"could not parse LUFS from ffmpeg output:\n{res.stderr[-2000:]}")
    val = float(m.group(1))
    if val < -120:
        raise RuntimeError(f"measured LUFS {val} suggests near-silence in {path}")
    return val


def probe_audio_stream(path: Path) -> dict[str, str]:
    """Pull codec/sample_rate/channels/bit_rate from a file's first audio stream."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,sample_rate,channels,bit_rate",
         "-of", "default=noprint_wrappers=1", str(path)],
        capture_output=True, text=True, check=True,
    )
    info: dict[str, str] = {}
    for line in res.stdout.strip().splitlines():
        k, _, v = line.partition("=")
        info[k] = v
    return info


def refine_end_by_correlation(
    y: np.ndarray, sr: int, start_sample: int, approx_end_sample: int,
    fingerprint_sec: float, search_sec: float,
) -> int:
    """Find the sample near approx_end that best matches the start fingerprint."""
    fp_len = int(fingerprint_sec * sr)
    fingerprint = y[start_sample : start_sample + fp_len]
    radius = int(search_sec * sr)
    search_start = max(start_sample + fp_len, approx_end_sample - radius)
    search_end = min(len(y), approx_end_sample + radius)
    search_area = y[search_start:search_end]
    if len(search_area) < len(fingerprint):
        raise RuntimeError("search area shorter than fingerprint; check start/duration")
    corr = signal.correlate(search_area, fingerprint, mode="valid")
    peak = int(np.argmax(corr))
    return search_start + peak


def encode_m4a(
    src_wav: Path, dst: Path, gain_db: float,
    sample_rate: int, channels: int, bitrate: str,
) -> None:
    """Encode src_wav to AAC m4a applying a fixed level shift.

    Uses `volume=<gain>dB` rather than `loudnorm` deliberately: loudnorm is a
    two-pass dynamic processor that compresses and limits, which alters the
    meditative texture. We want a level shift only.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-nostats",
         "-i", str(src_wav),
         "-af", f"volume={gain_db:+.3f}dB",
         "-ar", str(sample_rate), "-ac", str(channels),
         "-c:a", "aac", "-b:a", bitrate,
         "-movflags", "+faststart",
         str(dst)],
        check=True,
    )


def main() -> None:
    args = parse_args()
    s = resolve_settings(args)
    start_sec = parse_time(args.start)
    approx_end_sec = start_sec + s["duration_min"] * 60.0

    if not args.input.exists():
        sys.exit(f"ERROR: input not found: {args.input}")
    if not s["reference"].exists():
        sys.exit(f"ERROR: reference not found: {s['reference']}")

    ref_info = probe_audio_stream(s["reference"])
    out_sr = s["sample_rate"] or int(ref_info.get("sample_rate", "44100"))
    out_ch = s["channels"]    or int(ref_info.get("channels", "2"))
    out_br = s["bitrate"] or (
        f"{int(ref_info['bit_rate']) // 1000}k"
        if ref_info.get("bit_rate", "").isdigit() else "192k"
    )
    print(f"Reference: {ref_info.get('codec_name')} "
          f"{ref_info.get('sample_rate')} Hz {ref_info.get('channels')} ch "
          f"{ref_info.get('bit_rate', '?')} bps")
    print(f"Output target: {out_sr} Hz {out_ch} ch {out_br} {s['codec']}")
    print(f"--- {args.input} ---")
    print(f"Start: {fmt_time(start_sec)}   Approx end: {fmt_time(approx_end_sec)}")

    print("Loading mono for cross-correlation...")
    y_mono, sr = librosa.load(str(args.input), sr=None, mono=True)
    start_sample = int(start_sec * sr)
    approx_end_sample = int(approx_end_sec * sr)
    if start_sample >= len(y_mono):
        sys.exit(f"ERROR: start ({fmt_time(start_sec)}) is past end of source.")
    if approx_end_sample > len(y_mono):
        sys.exit(f"ERROR: start+duration ({fmt_time(approx_end_sec)}) is past end of source.")

    print(f"Searching ±{s['search_sec']}s around approx end for waveform match...")
    end_sample = refine_end_by_correlation(
        y_mono, sr, start_sample, approx_end_sample,
        s["fingerprint_sec"], s["search_sec"],
    )
    end_sec = end_sample / sr
    print(f"Refined end: {fmt_time(end_sec)}  (loop length {fmt_time(end_sec - start_sec)})")

    print("Loading stereo for cut...")
    y_full, _ = librosa.load(str(args.input), sr=sr, mono=False)
    if y_full.ndim == 1:
        loop_audio = y_full[start_sample:end_sample]
    else:
        loop_audio = y_full[:, start_sample:end_sample].T  # soundfile wants (n, ch)

    with tempfile.TemporaryDirectory() as td:
        temp_wav = Path(td) / "cut.wav"
        sf.write(str(temp_wav), loop_audio, sr, subtype="PCM_24")

        print("Measuring LUFS-I (reference, source)...")
        ref_lufs = measure_lufs_i(s["reference"])
        src_lufs = measure_lufs_i(temp_wav)
        gain_db = ref_lufs - src_lufs
        print(f"  reference: {ref_lufs:+.2f}   source: {src_lufs:+.2f}   gain: {gain_db:+.2f} dB")

        print(f"Encoding {args.output}...")
        encode_m4a(temp_wav, args.output, gain_db, out_sr, out_ch, out_br)

    print("Re-measuring output LUFS-I...")
    out_lufs = measure_lufs_i(args.output)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_name,sample_rate,channels,bit_rate:format=duration",
         "-of", "default=noprint_wrappers=1", str(args.output)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()

    print("\n=== RESULT ===")
    print(f"Output:        {args.output}")
    print(f"Loop start:    {fmt_time(start_sec)}")
    print(f"Loop end:      {fmt_time(end_sec)}")
    print(f"Loop length:   {fmt_time(end_sec - start_sec)}")
    print(f"Ref  LUFS-I:   {ref_lufs:+.2f}")
    print(f"Src  LUFS-I:   {src_lufs:+.2f}")
    print(f"Gain applied:  {gain_db:+.2f} dB")
    print(f"Out  LUFS-I:   {out_lufs:+.2f}  (delta vs ref: {out_lufs - ref_lufs:+.2f})")
    print("--- ffprobe ---")
    print(probe)


if __name__ == "__main__":
    main()
