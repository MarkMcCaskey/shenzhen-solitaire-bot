# SHENZHEN I/O Solitaire auto-win bot

Plays the SHENZHEN I/O solitaire minigame on repeat to farm the win-count
achievement. Reads the board by screen capture + pixel-hash recognition, solves
it (perfect-information search), and plays it with synthetic mouse drags. Tolerant
by design: after each move it re-reads the board and re-solves on any divergence.

macOS / Apple Silicon only (Quartz capture + CGEvent input).

## How it works

```
cards -> state -> moves -> solver        pure logic (no macOS dep, fully tested)
geometry -> capture -> recognize          screen read  (Retina-correct, occlusion-immune)
io_mouse -> actions                        screen write (multi-segment Quartz drags)
executor -> orchestrator                   execute-verify-recover loop
calibrate                                  one-time setup from real screenshots
```

The solver ships with **unlimited group moves** (`supermove: unlimited`): only
under that rule are ~98% of deals solvable, matching Zachtronics' figure —
strong evidence it's the real rule. Unsolvable/timeout deals just re-deal.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Grant the terminal running the bot two macOS permissions, then **relaunch it**:
System Settings → Privacy & Security → **Screen Recording** and **Accessibility**.
Run the game **windowed**.

```bash
PYTHONPATH=src .venv/bin/python -m shenzhen.cli doctor   # checks both permissions
```

## Calibration (one time, with the solitaire on screen)

```bash
CLI="PYTHONPATH=src .venv/bin/python -m shenzhen.cli"
$CLI calibrate-window                 # discover + save the game window
$CLI overlay                          # draw anchors on a capture -> assets/debug/overlay.png
# tune config/geometry.yaml until the dots/boxes land on cards, re-run overlay
$CLI skeleton                         # assets/debug/labels.json (blank)
# fill labels.json by reading a fresh deal (every face appears once)
$CLI build-table --labels assets/debug/labels.json   # -> config/recognizer.json, templates.npz
$CLI read-once                        # confirm the parsed board matches the screen
```

If buttons (NEW GAME) respond but dragged cards never pick up (no pick-up sound),
the game's hit area is offset from the drawn cards. Measure the vertical shift in
logical points and set it as a top-level `mouse_dy:` in `config/geometry.yaml`
(e.g. `mouse_dy: 13`); it only moves mouse targets, not screen reads.

## Run

```bash
$CLI run --target 100        # play until 100 wins; Ctrl-C or mouse-to-top-left to abort
```

## Tests

```bash
.venv/bin/python -m pytest -q       # pure-logic + solver + geometry (no game needed)
$CLI solve-seed --seed 3            # solve a synthetic deal offline
```
