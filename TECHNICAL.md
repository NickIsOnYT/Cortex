# Cortex - Technical Notes

This file covers the implementation, launchers, internals, and development notes. For the user guide, see [README.md](README.md).

## Stack and design constraints

- **Python 3.10+** with **Tkinter**. The runtime uses only the standard library; `requirements.txt` is intentionally comment-only for now.
- The GUI uses classic `tk` widgets with flat custom styling. `ttk` is not used.
- **Single module:** `cortex.py` contains the non-Tk core logic at the top and the Tkinter interface below it, with `main()` as the entry point.
- **Appearance:** dark grayscale palette, dark gray primary button (`PRIMARY_BG = "#3b3b40"`) with light text, and red (`ERROR = "#ff7b72"`) as the only non-grayscale accent, reserved for errors.
- **Branding:** the OS title bar carries the Cortex name and icon (`Logo.ico` / `Logo.png`). The main window content itself has no header logo, app name, or tagline.
- **No persistence:** backup, size-unit, and opener choices live in memory for the current session only.

## Repository layout

| File | Purpose |
| --- | --- |
| `cortex.py` | Core corruption logic and the Tkinter GUI |
| `cortex.pyw` | Console-less Windows launcher; calls `cortex.main()` |
| `run.bat` | Windows bootstrapper: finds Python, checks Tkinter, installs requirements, launches `cortex.pyw` with `pythonw.exe` |
| `requirements.txt` | Runtime pip requirements; currently comments only |
| `test_cortex.py` | `unittest` suite for the non-Tk core logic |
| `Logo.png`, `Logo.ico` | Window and title-bar icons |
| `README.md` | User guide |
| `TECHNICAL.md` | This file |

## Running and launching

### Directly

```sh
python cortex.py
```

`main()` creates a `tk.Tk()` root, builds `CortexApp(root)`, and runs `root.mainloop()`. If no graphical display is available (`tk.TclError`), it prints a message to stderr and exits with code 1.

```sh
python cortex.pyw
```

`cortex.pyw` is a thin wrapper that imports `main` from `cortex`. On Windows, `.pyw` files run under `pythonw.exe`, so no console window appears.

### `run.bat` (Windows)

`run.bat` is a CRLF batch file that:

1. Changes to its own directory.
2. Picks the first Python 3.10+ interpreter from `py`, `py -3`, then `python` on `PATH`.
3. Checks that `import tkinter` succeeds.
4. Ensures `pip` is available (`ensurepip --upgrade` if missing) and runs `pip install -r requirements.txt`. With the current comment-only file this is effectively a no-op.
5. Resolves `pythonw.exe` next to the selected interpreter (falling back to `sys.executable` if there is no sibling `pythonw.exe`), then starts `cortex.pyw` via `start "" "%LAUNCHER%" ...`.
6. Reports missing Python, missing Tkinter, failed `pip install`, or a missing launcher, pausing so the error stays readable.

Keep `run.bat` saved with CRLF line endings after editing.

Platform notes:

- On Windows, `os.startfile` handles **Open** with the system default program.
- On macOS, the default opener is `open`; on other platforms it is `xdg-open`.
- The dark title bar code only runs on Windows and silently does nothing elsewhere.

## Core logic (no Tk required)

These functions and types live at the top of `cortex.py` and are covered by `test_cortex.py`.

### `parse_hex(text) -> int`

- Strips surrounding whitespace, removes underscores, and accepts an optional `0x` / `0X` prefix.
- Remaining characters must be hex digits (`0-9`, `A-F`, `a-f`); signs, spaces inside the value, and other characters are rejected with `ValueError`.
- Leading zeros and arbitrary length are allowed.

### `validate_ranges(file_size, start, end, value_min, value_max) -> None`

Raises `RangeError(message, field)` when a request is invalid. `field` identifies the offending input (`file`, `start`, `end`, `min_value`, `max_value`) so the GUI can focus the right widget.

Rules:

- File must be non-empty.
- `start` and `end` must be non-negative, with `start <= end`.
- `start` and `end` must be within `0 .. file_size - 1` (the end offset is inclusive).
- `value_min` and `value_max` must be within `0x00 .. 0xFF`, with `value_min <= value_max`.

### `next_backup_path(path) -> Path`

Returns `<name>.bak`, or `<name>.bak.1`, `<name>.bak.2`, ... for the first name that does not exist. Existing backups are never overwritten.

### `corrupt_file(path, start, end, value_min=0x00, value_max=0xFF, *, backup=True) -> CorruptionResult`

1. Checks the path exists and is a regular file (`FileNotFoundError` / `IsADirectoryError` otherwise).
2. Re-validates the ranges against the current file size.
3. If `backup` is true, copies the original with `shutil.copy2` (preserving metadata) to `next_backup_path(path)` before any write.
4. Opens the file in `r+b` mode, seeks to `start`, and writes the inclusive range in chunks of `CHUNK_SIZE` (1 MiB). The file is never truncated, so its size is unchanged.
5. Returns `CorruptionResult(bytes_changed=end - start + 1, backup_path=backup_path)`; `backup_path` is `None` when `backup` is false.

Random values come from `_random_chunk(rng, count, value_min, value_max)` using a fresh `random.Random()` instance:

- Full range (`0x00` to `0xFF`): `rng.randbytes(count)`.
- Single value (`value_min == value_max`): that byte repeated `count` times.
- Partial range: `rng.choices(range(value_min, value_max + 1), k=count)`, so every byte is chosen uniformly and independently from the inclusive range.

The RNG is Python's Mersenne Twister, not a cryptographic generator.

### Display and hex helpers

- `format_hexdump(data, base_offset=0) -> str`: 16-byte rows. Each line has an 8-digit uppercase hex offset, two groups of 8 hex bytes, and an ASCII column where printable bytes (`0x20`-`0x7E`) are shown literally and everything else becomes `.`. Partial rows keep the hex columns aligned.
- `max_hex_offset(file_size, page_size) -> int`: largest row-aligned (16-byte) page start for the hex viewer. For files larger than a page it starts from `file_size - page_size`, rounds up to the next 16-byte row, and caps below `file_size`, so the final bytes of the file stay visible. Files that fit in one page return 0.
- `format_size(size, unit="bytes") -> str`: display-only formatter. `SIZE_UNITS` defines `bytes`, `KB`, `MB`, and `GB`; `1 KB = 1,024 bytes`. Bytes use comma grouping and singular `1 byte`. Other units show `0 <unit>` for zero, two decimals by default, extra decimals (up to six) so tiny non-zero sizes do not display as zero, and `<0.000001 <unit>` below that. Negative sizes and unknown units raise `ValueError`.

Only the file size readout in the TARGET FILE header uses `format_size`. Selection counts, validation summaries, status messages, confirmation dialogs, and hex viewer info stay in exact byte counts.

## GUI structure

`CortexApp` builds the main window:

1. **Header row:** status label on the left, **Settings** button on the right. This replaces the old subtitle line.
2. **TARGET FILE card:** file meta on the right (displayed size and last offset, or the empty/unavailable state), path field, and **Browse...**; below are **View hex** and **Open**.
3. **Card row:** OFFSET RANGE (start/end) and VALUE RANGE (min/max) side by side, each with live summary text.
4. **Action row:** right-aligned **Randomize values** primary button.

### Fonts, colors, and sizing

- `_pick_font` chooses the first installed family from a candidate list: Segoe UI, Inter, Helvetica Neue, DejaVu Sans, Arial for UI text; Cascadia Mono, Consolas, DejaVu Sans Mono, Menlo, Courier New for monospace text.
- Colors are module constants near the top of the UI section: `BG`, `PANEL`, `PANEL_BORDER`, `FIELD`, `FIELD_BORDER`, `TEXT`, `SUMMARY`, `MUTED`, `DIM`, `PRIMARY_*`, `SECONDARY_*`, `ERROR`, `SELECT_BG`, and `STATUS_COLORS`.
- Initial window width is 760 px. `_apply_initial_geometry()` lets Tk compute the required height for the content (459 px on the Windows development setup), sets that as the window height, and uses it as the minimum height; minimum width is 720 px.
- The header status label wraps at `wraplength=570`. `_set_status()` schedules `_fit_window_height()` with `after_idle`: if a multi-line status raises the required height, the window grows to fit; when the status fits on one line again, it shrinks back only if the user has not manually resized the window (`current == self._fitted_height`). Exact pixel sizes can vary with platform fonts.

### Validation and feedback

- `StringVar` traces call `_refresh_feedback()` as the range fields change. `_offset_summary()` and `_value_summary()` provide the inline text and error colors.
- Status messages use `_set_status(message, kind)` with `neutral`, `info`, `success`, or `error` mapped through `STATUS_COLORS`. Errors are the only red text.
- `_on_randomize` validates through `_collect_inputs()`, which maps `RangeError.field` values back to the relevant entry (or the Browse button for file errors).

### Background corruption

- `_on_randomize` validates, asks for confirmation when backups are disabled, calls `_set_busy(True)`, and starts a daemon thread named `cortex-corrupt`.
- The worker calls `corrupt_file(...)` and puts `("ok", CorruptionResult)` or `("error", exception)` on a `queue.Queue`.
- `_poll_job()` checks the queue every 60 ms via `root.after`, then finishes on the Tk main thread: clears the busy state, refreshes file metadata and summaries, and sets a success or error status.
- While busy, `_set_busy(True)` disables the range fields, **Browse...**, **Settings**, **View hex**, **Open**, and **Randomize values** (which changes to `Corrupting...` with a darker busy color). `_on_close` shows an info dialog instead of closing while a job is running.

### File actions

- **View hex** and **Open** are enabled only when a file is selected, still available on disk, and no job is running. `_selected_file_for_action()` re-checks the file and refreshes metadata before acting.
- **Open** uses `_launch_file(path, program)` (`subprocess.Popen([program, path], cwd=path.parent)`) when a custom program is set in Settings. Otherwise `_launch_default_file(path)` uses `os.startfile` on Windows, `open` on macOS, or `xdg-open` elsewhere. Launch failures are reported in the status line.
- **View hex** keeps a single `_hex_window` reference: asking again for the same file refreshes and focuses it; changing files replaces it.

## Settings window

`SettingsWindow` is a `tk.Toplevel` child of the main window:

- Non-resizable, `transient` over the root, centered over it using its requested size, and modal (`grab_set` scheduled with `after_idle`, released on close).
- Closes via **Close**, `Esc`, or the window's X button; closing clears `app._settings_window`.
- The **Settings** button is disabled while a corruption job is running, and `_on_open_settings` ignores requests while busy. Re-requesting settings while it is open just lifts and focuses the existing window.
- All controls edit shared session state directly, so changes apply immediately:

| Section | Control | Shared state / behavior |
| --- | --- | --- |
| FILE SIZE | Bytes / KB / MB / GB | `app.set_size_unit(unit)` validates against `SIZE_UNITS`, stores `app.size_unit`, and calls `_refresh_file_meta()` |
| BACKUP | Keep a backup of the original (.bak) | Bound to `app.backup_var` (`BooleanVar`, default `True`) |
| OPEN WITH | Choose program... / Use default | Reads and writes `app.opener_path` |

- **Choose program...** opens `filedialog.askopenfilename(parent=self, ...)` starting in the current program's folder or the home directory. Windows filters `.exe` plus all files; other platforms allow all files. Cancelling changes nothing. A path that is not a file reports `That program could not be found.` in red and leaves the previous choice intact. A valid choice updates the path label, enables **Use default**, sets feedback, updates the main status line, and does **not** launch the file.
- **Use default** clears `app.opener_path`, disables itself, sets feedback and status, and restores `System default` in the window.
- Reopening Settings always syncs from current app state and starts with empty feedback.

## Hex viewer

`HexViewer` is a non-resizable `tk.Toplevel` titled `Hex view - <filename>`; constants are `HEX_PAGE_SIZE = 512`, `HEX_ROW_SIZE = 16`, and `HEX_WHEEL_ROWS = 3`.

- **Layout:** offset entry, **Go**, **Refresh**, and a "512-byte pages" hint on top; a read-only `tk.Text` dump (80x32 characters, no wrapping); an info label and **Previous** / **Next** buttons at the bottom.
- **Loading:** `_load(offset)` stats the file, validates the offset, reads at most one page (512 bytes) from disk, formats it with `format_hexdump`, and sets the info text `Showing 0xA to 0xB of 0xSIZE (N bytes).` Partial final pages show only the bytes that exist.
- **Go:** parses hex with `parse_hex`; invalid offsets are reported in red in the info label and the entry is selected. An offset outside the file is rejected without changing the current page.
- **Paging:** **Previous** subtracts one page (clamped at 0); **Next** adds one page (clamped at `max_offset`). `Page Up` / `Page Down` and `Esc` are bound on the window. Buttons are disabled at the ends.
- **Mouse wheel:** three rows (48 bytes) per notch, scaled by `max(1, abs(delta) // 120)` on Windows/macOS `<MouseWheel>` and handled for X11 `<Button-4>` / `<Button-5>`. Targets are clamped to `0 .. max_offset` and snapped to 16-byte rows; scrolling is a no-op for single-page or empty files.
- **Scrollbar:** `_HexScrollbar` is a custom `tk.Canvas` because the native `tk.Scrollbar` stayed white on Windows and `ttk` theming is not used. It draws a flat thumb (full-height disabled thumb when there is nowhere to scroll), supports dragging and trough clicks (page jumps), and calls back into `_scroll_to`. `set_view(offset, maximum, page, visible)` updates it.
- **Refresh** reloads the current offset from disk after corruption or external changes, resetting scrollbar state if the file becomes unreadable.
- **Special states:** empty files show `(This file is empty.)` with `Empty file - nothing to show.`; unreadable files show the error text and a red info line. Both disable navigation. Single-page files disable both navigation buttons and scrolling.
- Navigation state is derived from `max_hex_offset`, so the last page always includes the end of the file. The viewer gets the dark Windows title bar like the main and settings windows.

## Dark title bar (Windows)

`apply_dark_title_bar(window)` is best-effort and wraps everything in `try/except`:

1. Resolves the top-level HWND with `GetAncestor(..., GA_ROOT)`.
2. Calls `DwmSetWindowAttribute` with attribute `20` (immersive dark mode), falling back to `19` on older builds.
3. Sets caption color (`35`), text color (`36`), and border color (`34`) using `_colorref`, which converts `#rrggbb` to Windows `0x00BBGGRR`.

It is called during setup and again on `<Map>` and after a 30 ms delay for the main window, `SettingsWindow`, and `HexViewer`. Non-Windows platforms and unsupported Windows versions simply skip it. Window icons use `iconbitmap` with `Logo.ico` on Windows and fall back to `iconphoto` with a scaled `Logo.png`.

## Tests

```sh
python -m unittest -v
```

`test_cortex.py` currently has 27 tests across six `unittest.TestCase` classes; they need no display and use temporary directories plus `unittest.mock`:

| Class | Coverage |
| --- | --- |
| `ParseHexTests` | Valid/invalid hex input |
| `ValidateRangesTests` | Offset/value validation boundaries and error fields |
| `CorruptFileTests` | Selective in-place overwrite, chunked writes, value ranges, backups and metadata, invalid/missing/empty files |
| `FormatHexdumpTests` | Row layout, padding, ASCII escaping, offset progression |
| `FormatSizeTests` | Byte/KB/MB/GB formatting, tiny non-zero values, bad input |
| `MaxHexOffsetTests` | Single-page files, page boundaries, row alignment, EOF visibility |

The Tk GUI is not covered by automated tests in this repository, and Pillow is not a runtime dependency.

## Known limitations and gotchas

- Writes happen in place with no journal or rollback. An I/O failure partway through can leave the file partially modified; if backups were enabled, the pre-run copy remains available.
- Backup name selection is check-then-copy, not atomic across multiple Cortex instances corrupting the same file at once.
- The random generator is not cryptographically secure.
- Settings are session-only and there is no config file.
- File sizes in KB/MB/GB use 1024-based units.
- `cortex.py` keeps lines at 100 characters or fewer; `test_cortex.py` has one pre-existing 106-character line.
