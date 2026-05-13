"""Find the calmest N-minute windows in a long audio file.

Scores every candidate start (at `step_sec` intervals) by RMS stability,
absence of sudden level changes, and onset density. Prints the top N
non-overlapping windows so you can pick a start time for cut.py.

Usage:
    python3 scripts/scan.py SOURCE.wav
    python3 scripts/scan.py SOURCE.wav --window-min 20 --top 10
    python3 scripts/scan.py SOURCE.wav --config my-config.toml
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import librosa
import numpy as np

from _common import db, fmt_time, load_config


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Find the calmest N-minute windows in a long audio file."
    )
    p.add_argument("input", type=Path, help="Source audio file (wav/flac/m4a/mp3/...).")
    p.add_argument("--config", type=Path, default=None,
                   help="Path to a TOML config file (default: ../defaults.toml).")
    p.add_argument("--window-min", type=float, default=None,
                   help="Target window length in minutes.")
    p.add_argument("--top", type=int, default=None,
                   help="Number of non-overlapping candidates to print.")
    p.add_argument("--step", type=float, default=None,
                   help="Candidate start interval in seconds.")
    p.add_argument("--analysis-sr", type=int, default=None,
                   help="Downsample audio to this rate for analysis (Hz).")
    return p.parse_args()


def resolve_settings(args: argparse.Namespace) -> dict:
    """CLI flags override config; config overrides hardcoded fallbacks."""
    cfg = load_config(args.config).get("scan", {})
    return {
        "window_min":    args.window_min   if args.window_min   is not None else cfg.get("window_min",   15.0),
        "top_n":         args.top          if args.top          is not None else cfg.get("top_n",        5),
        "step_sec":      args.step         if args.step         is not None else cfg.get("step_sec",     5.0),
        "analysis_sr":   args.analysis_sr  if args.analysis_sr  is not None else cfg.get("analysis_sr",  22050),
        "frame_hop_sec": cfg.get("frame_hop_sec", 1.0),
        "subwin_sec":    cfg.get("subwin_sec",    5.0),
    }


def compute_envelopes(
    y: np.ndarray, sr: int, frame_hop_sec: float
) -> tuple[np.ndarray, np.ndarray]:
    """Return (rms, onset_strength) per frame, length-aligned."""
    hop = int(frame_hop_sec * sr)
    frame = hop * 2
    rms = librosa.feature.rms(y=y, frame_length=frame, hop_length=hop)[0]
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    n = min(len(rms), len(onset))
    return rms[:n], onset[:n]


def score_windows(
    rms: np.ndarray, onset: np.ndarray,
    window_sec: float, step_sec: float, frame_hop_sec: float, subwin_sec: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Score every candidate window. Returns (starts, rms_means, rms_cvs, max_jumps, onset_means)."""
    n = len(rms)
    duration = n * frame_hop_sec
    last_start = duration - window_sec
    starts = np.arange(0.0, last_start, step_sec)

    frames_per_window = int(window_sec / frame_hop_sec)
    frames_per_subwin = int(subwin_sec / frame_hop_sec)

    rms_means, rms_cvs, max_jumps, onset_means = [], [], [], []
    for s in starts:
        i0 = int(s / frame_hop_sec)
        i1 = i0 + frames_per_window
        if i1 > n:
            break
        rms_win = rms[i0:i1]
        onset_win = onset[i0:i1]

        m = rms_win.mean()
        cv = rms_win.std() / max(m, 1e-10)

        usable = (len(rms_win) // frames_per_subwin) * frames_per_subwin
        sub_means = rms_win[:usable].reshape(-1, frames_per_subwin).mean(axis=1)
        sub_db = db(sub_means)
        max_jump = float(np.max(np.abs(np.diff(sub_db)))) if len(sub_db) > 1 else 0.0

        rms_means.append(float(m))
        rms_cvs.append(float(cv))
        max_jumps.append(max_jump)
        onset_means.append(float(onset_win.mean()))

    starts = starts[: len(rms_means)]
    return (starts,
            np.array(rms_means), np.array(rms_cvs),
            np.array(max_jumps), np.array(onset_means))


def pick_top_n(
    starts: np.ndarray, score: np.ndarray, window_sec: float, top_n: int,
) -> list[tuple[float, int]]:
    """Greedy non-overlapping top-N by lowest score."""
    order = np.argsort(score)
    picked: list[tuple[float, int]] = []
    for idx in order:
        if not np.isfinite(score[idx]):
            break
        s = float(starts[idx])
        if any(abs(s - p) < window_sec for p, _ in picked):
            continue
        picked.append((s, int(idx)))
        if len(picked) >= top_n:
            break
    return picked


def print_results(
    picked: list[tuple[float, int]], window_sec: float,
    rms_means: np.ndarray, rms_cvs: np.ndarray,
    max_jumps: np.ndarray, onset_means: np.ndarray, score: np.ndarray,
    window_min: float,
) -> None:
    print(f"\n--- TOP {len(picked)} CALM {window_min:g}-MIN WINDOWS ---")
    print(f"{'rank':>4}  {'start':>11}  {'end':>11}  {'rms(dB)':>8}  "
          f"{'rms_cv':>7}  {'maxJump(dB)':>11}  {'onset':>6}  {'score':>6}")
    for rank, (s, idx) in enumerate(picked, 1):
        print(f"{rank:>4}  {fmt_time(s):>11}  {fmt_time(s + window_sec):>11}  "
              f"{db(rms_means[idx]):>8.2f}  {rms_cvs[idx]:>7.3f}  "
              f"{max_jumps[idx]:>11.2f}  {onset_means[idx]:>6.3f}  {score[idx]:>6.2f}")
    print("\nLower score = calmer. maxJump(dB) is the best perceptual tiebreaker.")
    print("Pick a start time and pass it to cut.py via --start.")


def main() -> None:
    args = parse_args()
    s = resolve_settings(args)
    window_sec = s["window_min"] * 60.0

    if not args.input.exists():
        sys.exit(f"ERROR: input file not found: {args.input}")

    print(f"Loading {args.input} @ {s['analysis_sr']} Hz mono...")
    y, sr = librosa.load(str(args.input), sr=s["analysis_sr"], mono=True)
    duration = len(y) / sr
    print(f"Duration: {fmt_time(duration)} ({duration:.1f}s)")

    if duration <= window_sec:
        sys.exit(
            f"ERROR: source ({duration:.1f}s) is shorter than the target window "
            f"({window_sec:.1f}s). Use a smaller --window-min."
        )

    print("Computing RMS and onset envelopes...")
    rms, onset = compute_envelopes(y, sr, s["frame_hop_sec"])

    print(f"Scanning candidate windows (step {s['step_sec']}s)...")
    starts, rms_means, rms_cvs, max_jumps, onset_means = score_windows(
        rms, onset, window_sec, s["step_sec"], s["frame_hop_sec"], s["subwin_sec"],
    )

    # Filter silent/loud edges via RMS percentile, then z-score the three metrics.
    lo, hi = np.percentile(rms_means, [10, 90])
    valid = (rms_means >= lo) & (rms_means <= hi)

    def z(x: np.ndarray) -> np.ndarray:
        mu = x[valid].mean()
        sd = x[valid].std() or 1.0
        return (x - mu) / sd

    score = z(rms_cvs) + z(max_jumps) + z(onset_means)
    score[~valid] = np.inf

    picked = pick_top_n(starts, score, window_sec, s["top_n"])
    print_results(picked, window_sec, rms_means, rms_cvs, max_jumps,
                  onset_means, score, s["window_min"])


if __name__ == "__main__":
    main()
