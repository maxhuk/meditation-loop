# CLAUDE.md — meditation-loop

Instructions for AI coding agents working in this repository. Humans should read [README.md](README.md) instead.

## What this repo is

A two-script pipeline that turns long ambient recordings into loopable m4a tracks matched in loudness and codec to a reference file. See [README.md](README.md) for the user-facing overview and [.claude/skills/meditation-loop/SKILL.md](.claude/skills/meditation-loop/SKILL.md) for the agent workflow.

## When to use the skill

If the user asks anything like "find a calm 15-minute section in `<file>` and save as m4a", "make this loopable", or "match the loudness of `<ref>`", run the skill at [.claude/skills/meditation-loop/SKILL.md](.claude/skills/meditation-loop/SKILL.md). Don't reinvent the workflow by calling ffmpeg directly.

## Repo conventions (read before editing)

- **Outputs are m4a, never mp3.** AAC priming samples + m4a edit-list gapless metadata loop cleanly in AVFoundation / `just_audio` / `audioplayers`; mp3 always has a perceptible click.
- **Loudness matching is fixed-gain only.** `loudnorm` is a two-pass dynamic processor that compresses and limits, which alters the meditative texture. The pipeline measures LUFS-I once with `ebur128` and applies a single `volume=<dB>` shift. Don't switch to `loudnorm`.
- **Codec settings come from the reference.** [scripts/cut.py](scripts/cut.py) probes sample rate / channels / bit rate from the file at `[reference].path` and matches them. Don't hardcode 224k AAC or 44.1 kHz — read the reference.
- **Sample-accurate loop seam, no crossfade.** Cross-correlation locates a sample where end ≈ start. A crossfade at the seam would defeat that alignment. If looping ever clicks, the fix is to re-run scan with a smaller `--step` and pick a different window.
- **Config in [defaults.toml](defaults.toml).** Brief-baked defaults live there with full comments. CLI flags override config. If you add a new tunable, add it to `defaults.toml` with a comment explaining when someone would change it.

## Python style and maintenance

These scripts are CLI tools, not a library. They should stay small, flat, and easy to read by someone who's never opened them before.

### Rules

1. **Stay flat.** No classes unless you genuinely need state across method calls (you don't here). Helper functions only when reused, or when a name clarifies a non-obvious step.
2. **One file = one concern.** [scripts/scan.py](scripts/scan.py) analyzes. [scripts/cut.py](scripts/cut.py) cuts. [scripts/_common.py](scripts/_common.py) holds genuinely-shared helpers. Don't merge them. Don't grow `_common.py` with things only one script uses.
3. **`pathlib.Path` over string paths.** Argparse parses to `Path` (`type=Path`). Only stringify at the boundary when passing to `subprocess` or `librosa.load`.
4. **Type hints on module-level functions.** Skip them inside `main()` — those are throwaway locals.
5. **`argparse` from stdlib, not `click` or `typer`.** These scripts are small enough that adding a CLI framework is overkill.
6. **`subprocess.run(..., check=True, capture_output=True, text=True)`** is the only allowed pattern. Never `shell=True`. Never `os.system`.
7. **Let exceptions propagate.** Don't catch `subprocess.CalledProcessError` or `librosa` errors just to re-raise them with a worse message. The original traceback is more useful.
8. **No silent fallbacks.** If the reference can't be probed, the script should die with a clear message — not silently use a default. Same for missing config keys when no CLI override is given.
9. **Print what you did.** Every run ends with a result block showing inputs and computed values (LUFS, gain, seam timestamps, codec stats). This is what makes the pipeline auditable.
10. **Comment WHY, not WHAT.** The cross-correlation block and the fixed-gain-vs-loudnorm choice both have non-obvious rationale — comment those. Don't comment lines like `start_sample = int(start_sec * sr)`.
11. **Don't add dependencies.** `librosa`, `numpy`, `scipy`, `soundfile` are enough. Anything else needs a real reason.
12. **Don't add features speculatively.** The scripts do "scan" and "cut". Adding a `preview` mode, a batch mode, or a TUI when no one asked is exactly the wrong instinct.

### When refactoring

- If `main()` in either script grows past ~60 lines, extract phases (e.g. `compute_envelopes`, `score_windows`, `encode_m4a`) into named functions in the same file. Don't move them to `_common.py` unless both scripts call them.
- If a constant appears in three places, hoist it into `defaults.toml`, not into a module-level constant in the script.
- If you're tempted to introduce a class, write the function version first. Almost always the class isn't needed.

### When adding new scripts

If the pipeline needs a third script someday (e.g. a batch processor, a preview tool), put it in `scripts/` next to the others. Reuse helpers from `_common.py`. Use the same CLI conventions: `argparse`, `--config` override, brief docstring at the top.

## File map

```
meditation-loop/
├── .claude/skills/meditation-loop/SKILL.md   # Agent workflow
├── scripts/
│   ├── _common.py                            # parse_time, fmt_time, db, load_config
│   ├── scan.py
│   └── cut.py
├── defaults.toml                             # Annotated config
├── requirements.txt
├── README.md                                 # End-user docs
└── CLAUDE.md                                 # This file
```

Local-only artifacts (the source `.wav` and the produced `.m4a`) are in `.gitignore` and are not committed.

## Verifying changes

If you modify a script, the smoke test is:

```sh
python3 scripts/scan.py --help
python3 scripts/cut.py --help
```

For a full end-to-end test you need a real source file and a real reference; the repo doesn't ship one. Use whatever the user has locally.

After a real run, the result block should show:

- `Out LUFS-I` within ±0.5 dB of `Ref LUFS-I`
- `codec_name=aac`, sample rate / channels / bit rate matching the reference
- Duration ≈ requested duration, ±the correlation search window (10s default)
