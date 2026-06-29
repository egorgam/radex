# Radex Obsidian 2: Fast Agent Context

## 0) One-screen TL;DR

- Repo is a Python BLE PoC for `Radex Obsidian 2`.
- Main code is in `radex_poc.py` (single-file core).
- Current CLI focus: `ble probe`, `ble poll`, `ble spectrum-auto`.
- BLE stack: `bleak` + optional live UI (`dash`/`plotly`) for spectrum.
- Measurement UUID family: `fe641701..fe641713-00b0-4240-ba50-05ca45bf8aab`.
- Spectrum flow uses NUS-like chars:
  - write cmd char: `6e400002-b5a3-f393-e0a9-e50e24dcca9e`
  - notify char: `6e400003-b5a3-f393-e0a9-e50e24dcca9e`
- Protocol decoding is partly heuristic (reverse-engineering state, not vendor spec).

## 1) What this project is (and is not)

- **Is:** research/integration utility to connect to device over BLE and extract telemetry/spectrum.
- **Is not:** production SDK with strict protocol guarantees, broad test coverage, or stable API.

## 2) Repo map

- `radex_poc.py` - primary executable and almost all logic:
  - scan/candidate detection
  - connect/reconnect logic
  - GATT probe/read/notify
  - measurement polling
  - spectrum command/notify decode
  - optional live Dash/Plotly server
- `README.md` - usage notes and historical context (partly ahead/behind actual CLI).
- `requirements.txt` - runtime deps (`bleak`, optional low-level libs).
- `pyproject.toml` - minimal project metadata, includes plotting dependency.

## 3) CLI cheat sheet (real entrypoints)

From repo root:

```bash
python3 radex_poc.py ble probe --target auto --notify-seconds 20
python3 radex_poc.py ble poll --target auto --interval 1.0 --count 10
python3 radex_poc.py ble spectrum-auto --target auto --refresh-count 8
```

Useful flags:

- `--direct` with full CoreBluetooth UUID to skip scanning (macOS flow).
- `--log-file <path>` to persist raw operational logs.
- `--scan-seconds`, `--reconnect-attempts` for reliability tuning.
- `ble spectrum-auto` extras:
  - `--live-plotly` (starts local Dash UI)
  - `--save-dir <path>` (CSV frame dump)
  - `--plotly-x-axis kev|channel`
  - `--plotly-log-y`

## 4) Data flow (mental model)

1. Discover devices (`BleakScanner.discover`), then filter likely Obsidian candidates.
2. Pick target (`auto` by RSSI or explicit id/name), connect (`BleakClient`).
3. One of:
   - **probe:** dump services/chars, read readable chars, subscribe to notify chars.
   - **poll:** read `fe641701..713` in loop and print typed summaries.
   - **spectrum-auto:** subscribe to notify char, write command packets, decode streaming frame.
4. Normalize outputs:
   - scalar telemetry (f32/u32/u16 interpretations)
   - spectrum frame padded/clamped to 1024 channels
5. Emit:
   - terminal + optional log file
   - optional CSV frames
   - optional live web graph

## 5) Key symbols in `radex_poc.py`

- Candidate detection:
  - `_is_obsidian_candidate(...)`
  - `_ble_pick_target(...)`
- Probe mode:
  - `_ble_gatt_dump(...)`
  - `ble_probe(...)`
- Poll mode:
  - `OBSIDIAN_MEAS_UUIDS`
  - `OBSIDIAN_MEAS_HINTS`
  - `ble_poll(...)`
- Spectrum mode:
  - `ble_spectrum_auto(...)`
  - `_spectrum_stream_u16_le(...)`
  - `_pad_spectrum_1024(...)`
  - `SpectrumLiveState`
  - `_start_plotly_dash_thread(...)`
- CLI:
  - `build_parser()`
  - `main()`

## 6) Protocol assumptions (important)

- Measurement fields are interpreted by heuristics:
  - `fe641709` is treated as likely "main display rate" candidate.
  - Other channels may be aux counters/flags/status.
- Spectrum stream framing assumption:
  - many notify chunks of 59/61 bytes carrying `u16 LE` bins with 1-byte carry
  - 12-byte terminal chunk: `4 * u16` + `u32` marker
  - final frame shape normalized to 1024 bins
- Keep these as **assumptions**, not formal spec.

## 7) Known mismatches / caveats

- `README.md` mentions older/extra modes (USB/ESRPC/raw) that are not the current main path in active parser.
- Optional live UI deps (`dash`, `plotly`) may need manual install if absent.
- No strong automated tests discovered in current repo state.

## 8) Suggested next actions for a new agent

1. Run `python3 radex_poc.py --help` and `python3 radex_poc.py ble --help` to verify local CLI reality.
2. Run `ble probe` with logging to confirm target device signatures in current environment.
3. Validate `poll` values against device screen to tighten channel semantics.
4. Capture several `spectrum-auto` sessions and compare frame stability/marker behavior.
5. If this moves beyond PoC, split `radex_poc.py` into modules (`ble_io`, `protocol`, `cli`, `ui`).

## 9) Copy-paste bootstrap prompt for a new chat

Use this to quickly onboard a fresh LLM agent:

```text
You are joining the Radex Obsidian 2 PoC repo.
Read AGENT_CONTEXT.md first, then inspect radex_poc.py.
Assume this is a BLE-first Python utility using bleak.
Treat protocol mappings as heuristic unless proven by logs.
When proposing changes, preserve existing CLI behavior for:
- ble probe
- ble poll
- ble spectrum-auto
Prioritize small, testable edits and include runnable commands.
```
