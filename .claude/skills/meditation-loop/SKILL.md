---
name: meditation-loop
description: Extract a calm, loopable section from an audio file and encode it as a meditation-friendly m4a, matched in loudness and codec to a reference track. Use when the user wants to turn a long recording (ambient, nature, drone, soundscape) into a seamlessly-looping meditation/breathwork asset, OR mentions cutting "a loop" / "a 10-min section" / "a meditation track" out of a longer audio file. Triggers on requests like "find a calm 15-min section in X and save as m4a", "make this loopable", or "match the volume/quality of <ref>.m4a".
requires:
  bins: ["ffmpeg", "ffprobe", "python3"]
  python: ["librosa", "numpy", "scipy", "soundfile"]
---

# Meditation Loop Skill

Turn a long audio file (typically 30+ min of ambient/drone/nature) into a sample-accurate, seamlessly-looping m4a suitable for meditation or breathwork apps. The output's loudness and codec are matched to a reference m4a so it slots into an existing sound library.

## What this skill is for

- The user has a source recording and wants a calm, loopable chunk from it
- They have (or the repo's `defaults.toml` configures) a reference audio file whose loudness/codec the output should match
- They want **m4a, not mp3**, because m4a's edit-list gapless metadata is honored by AVFoundation / most modern players, sidestepping mp3's priming-sample gap

## What this skill is NOT for

- General audio editing (use ffmpeg directly)
- Cutting to a known timestamp without loop-alignment (use ffmpeg `-ss`/`-t`)
- Crossfade-based looping or stitching multiple sources (different problem)
- Music with drums / clear rhythm / vocals — the calm-window scorer assumes ambient/drone material

## How seamless looping works here

Two pieces, both required:

1. **Sample-accurate loop seam.** The cut's end waveform is matched to the start waveform via cross-correlation, so when the file loops, sample N+1 = sample 1 (close enough that no click is audible).
2. **m4a gapless metadata.** AAC has encoder priming samples; mp3 has decoder padding. m4a in MP4 with `-movflags +faststart` + a standard edit list is treated as gapless by AVFoundation, modern Apple players, and most third-party gapless-capable players. Flutter's `just_audio` / `audioplayers` honor this.

Do NOT add a crossfade at the seam. A crossfade makes true-start differ from true-end, which the cross-correlation specifically avoids. Only consider a crossfade as a fallback if the user reports an audible click after the correlation has locked in.

## Workflow

### Step 1 — Confirm inputs

Check what's in `defaults.toml` first. Most users will only need to set:
- `[reference].path` (their library reference)

If the user's prompt names a source file and possibly a non-default duration/reference, take those at face value. If anything important is missing, use AskUserQuestion.

### Step 2 — Probe (optional sanity check)

For unfamiliar reference files, run `ffprobe` to confirm it's a real audio stream. For very large or unfamiliar source files, run `ffprobe -show_format` to confirm duration.

### Step 3 — Scan for calm windows

```bash
python3 scripts/scan.py <source>
```

Or with explicit overrides:

```bash
python3 scripts/scan.py <source> --window-min 20 --top 5
```

The script prints a ranked table. Relay it to the user with a one-line note: `maxJump(dB)` is the most useful tiebreaker — lower means no perceptible level changes.

### Step 4 — Let the user pick

Ask which start time to use. If the user has said "just pick" or "don't ask", use rank 1, preferring the lowest `maxJump(dB)` when the top two scores are within ~0.5.

### Step 5 — Cut, match loudness, encode

```bash
python3 scripts/cut.py \
    --input <source> \
    --output <out.m4a> \
    --start "MM:SS.mmm"
```

The script:
1. Cross-correlates a 5s fingerprint from start against ±10s around `start + duration` for a sample-accurate end.
2. Slices stereo audio losslessly to a temp 48 kHz / 24-bit WAV.
3. Measures integrated LUFS of both reference and cut via `ffmpeg ebur128`.
4. Encodes m4a applying a **fixed `volume=<gain>dB`**, NOT `loudnorm`. `loudnorm` compresses and limits and will change the meditative texture. We only want a level shift.
5. Re-measures the output LUFS and prints before/after.

Output codec settings are probed from the reference, so a 192k reference produces 192k output, etc.

### Step 6 — Report and suggest a listen-test

Print the result block. Suggest the user listen across the loop boundary in a gapless-capable player (Apple Music, VLC with gapless on, or the target app itself). If they hear a click, the fix is to re-run scan with smaller `--step` (e.g. 2s) and pick a different candidate — NOT to add a crossfade.

## Edge cases

- **Source is mono.** Both scripts handle it; output is encoded stereo via ffmpeg's resampler.
- **Source shorter than target window.** Scan errors out. Suggest a smaller `--window-min`.
- **All top candidates have similar scores.** Source is uniformly calm; rank 1 is fine.
- **Reference is mp3 or wav.** ebur128 still measures fine. Codec settings still probed — but the output is always AAC m4a regardless.
- **No detectable LUFS** (silence). ebur128 returns `-inf`; the script raises. Rescan and pick a different window.

## Files in this skill / repo

This skill lives inside its repository: when you see it, the repo root is the parent of `.claude/`. Key files at the repo root:

- `scripts/scan.py` — Phase 1 analysis CLI
- `scripts/cut.py` — Phase 2 cut/match/encode CLI
- `scripts/_common.py` — shared helpers (parse_time, fmt_time, db, load_config)
- `defaults.toml` — annotated default config; user-editable
- `CLAUDE.md` — repo conventions and Python best practices for maintenance
- `README.md` — end-user documentation

## Design decisions worth keeping

- **Two scripts, not one.** The user picks the window between scan and cut. One-shot defeats the point — humans hear "calm" better than the heuristic ranks it.
- **Fixed gain over loudnorm.** Meditation audio loses character under dynamic compression. A level shift is honest; ebur128's integrated LUFS is already perceptual.
- **Match the reference's codec by probing.** Don't hardcode 224k AAC. If the user's target app uses 128k mono, copy that.
- **Cross-correlation on mono.** Stereo correlation is slower and rarely changes the picked sample.
- **No crossfade at the seam.** It would defeat the sample-accurate alignment. The whole point of the correlation step is to make the seam disappear.
