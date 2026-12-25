# AGENTS.md

Repository guidance for autonomous coding agents working in `easyCCD`.

## 1) Project snapshot

- Language/style: Python with postponed annotations (`list[int]`, `X | None`, `from __future__ import annotations`)
- App type: Desktop GUI (PySide6 + pyqtgraph) with serial communication
- Entry point: `src/main.py`
- Runtime deps (`requirements.txt`): `PySide6`, `pyserial`, `pyqtgraph`, `numpy`
- Current maturity: PySide6 desktop app; see `pyproject.toml`, `uv.lock`, `tests/` and [capture notes](docs/采集与回放.md)

## 2) Repository layout

- `src/main.py` — app bootstrap (`QApplication`, `MainWindow`)
- `src/ui/` — UI composition + event handling (`main_window.py`)
- `src/ui/widgets/` — reusable widgets (`waveform_widget.py`, `data_table_widget.py`)
- `src/comm/` — serial I/O manager + frame parsing (`serial_manager.py`)
- `src/core/` — capture handoff (`capture.py`), filtering and threshold algorithms
- `src/core/csv_io.py` — Qt-free CSV codecs and atomic writes; `src/core/firmware_replay.py` and `src/replay.py` — [robot replay and version history](docs/固件回放与版本演化.md).
- `src/core/dataset_*.py` — [portable experiments](docs/数据集实验室.md), `src/dataset.py` — headless batch CLI; `src/ui/dataset_dialog.py` — optional lab UI.
- `src/ui/controllers/` — live preview, recording, CSV playback, filters and threshold controls
- `src/core/filters/` — filter ABC + concrete filters (`mean`, `median`, `gaussian`)
- `src/utils/` — helpers and mock generators
- `tests/` — stdlib unittest; use offscreen Qt for GUI tests

## 3) Build / run / lint / test commands

From the project root, use `uv sync` then `uv run src/main.py`. With an activated environment:

```powershell
$env:QT_QPA_PLATFORM='offscreen'
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p "test_live_capture.py" -v
python tests/bench_preview.py
Remove-Item Env:QT_QPA_PLATFORM
```

`pyproject.toml` defines optional dev tools. If installed, use `ruff check src tests` and `mypy src` separately. Do not claim they pass without running them.

### Lightweight sanity check

```bash
python -m compileall src tests
```

## 4) Coding conventions observed in this repo

Follow existing patterns unless a deliberate refactor changes standards.

### Imports

1. Keep `from __future__ import annotations` at top of modules.
2. Group imports with blank lines: stdlib → third-party → local imports.
3. Prefer explicit imports; avoid wildcard imports.
4. In `src/`, local imports are package-style absolute (`from core.filter_pipeline import FilterPipeline`).

### Formatting

1. 4-space indentation, no tabs.
2. Keep spacing around operators/commas consistent.
3. Use blank lines between logical blocks/classes/functions.
4. Ruff line-length is 120; prefer readability.

### Types and annotations

1. Add annotations for parameters and return values.
2. Use modern built-in generics (`list[int]`, `dict[str, int | float]`).
3. Use `X | None` instead of `Optional[X]` in new code.
4. Keep type hints inline (no legacy type comments).

### Naming

1. `snake_case` for functions, methods, variables.
2. `PascalCase` for classes.
3. `UPPER_CASE` for constants/class constants (`HEADER`, `PAYLOAD_LEN`, `POINT_COUNT`).
4. Prefix private/internal members with `_`.

### Error handling

1. Validate inputs early; raise specific exceptions (`ValueError`, `TypeError`, `KeyError`).
2. Catch narrow exceptions when possible (`except (TypeError, ValueError)` etc.).
3. Broad `except Exception` is acceptable only at UI/callback safety boundaries.
4. For recoverable failures, use graceful fallback (e.g., return raw data, update status labels).

### Architecture patterns

1. Keep algorithmic logic in `src/core/`, not inside UI widgets.
2. Filters implement `FilterBase.apply(...)` and expose `name` + `default_params`.
3. `FilterPipeline` composes ordered filter execution.
4. Keep raw acquisition independent of Qt. Use `CaptureBuffer.push` from the worker and timer-driven preview in the GUI. Queue only low-rate lifecycle signals, not a redraw for every frame.
5. Preserve payload assumptions where present (128 points, clamped uint8-friendly values).

## 5) Testing guidance for future changes

1. Core filter changes: add tests in `tests/test_filter_pipeline.py` or `tests/test_filters_*.py`.
2. Serial parsing changes: add deterministic frame parsing tests.
3. Use offscreen `QApplication` and mock serial ports and dialogs. Test cancellation, overflow, disconnect and CSV compatibility.
4. Prefer deterministic fixtures over random-only assertions.

## 6) Agent operating rules for this repository

1. Before editing, inspect neighboring modules and match local style/patterns.
2. Keep changes scoped; avoid unrelated refactors.
3. If adding dependencies/tools, update `requirements.txt` and document commands.
4. If adding lint/test/type tooling, also add config files and update this AGENTS.md.
5. Never claim test/lint/build success without running commands and capturing output.

## 7) Cursor / Copilot rules check

During this analysis, these files were searched and **not found**:

- `.cursorrules`
- `.cursor/rules/`
- `.github/copilot-instructions.md`

If they are added later, fold their guidance into this file and resolve any conflicts explicitly.

## 8) Data invariants

- Keep ordinary playback permissive and time-sorted. Firmware comparisons must use strict raw v2 in file order with FIR resets at batch changes and frame gaps. Never choose an executable from CSV contents. Set `EASYCCD_REPLAY_ENGINE` to the trusted robot host build to run all cross-repository integration tests.
- Preserve the first 132 v2 CSV columns and old-file playback. Only mark newly acquired, unfiltered payloads as raw. The PC timestamp is not MCU sample time.
- Keep latest-only preview separate from the bounded per-batch deque. Never change capacity mid-recording or remove batches on cancelled/failed export.
- The experiment sink only enqueues; never do file I/O or Qt work in `CaptureBuffer.push`. Never publish interrupted runs as complete. Keep raw bytes separate from annotations, validate checksums and segment boundaries, and score only labeled frames. Compare only identical corpora and labels. Keep real data, reports and binaries out of Git.
- No real hardware is required for unit tests. Distinguish simulated throughput from hardware measurements.

For non-trivial changes, include a brief “verification performed” note listing exact commands run.
