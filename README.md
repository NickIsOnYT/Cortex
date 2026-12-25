# Cortex

A small, deliberately destructive file corrupter with a Tkinter GUI.

Pick a file, choose an inclusive hex offset range, choose a range of byte values, and hit **Randomize values**. Cortex overwrites the selected bytes in place with random values from the chosen range.

## Run

Requires Python 3.10+ with Tkinter (bundled with the official Windows/macOS installers; on Debian/Ubuntu install `python3-tk`).

### Windows

- **Easiest:** double-click `run.bat`. It finds a suitable Python, checks Tkinter, installs anything listed in `requirements.txt`, and launches `cortex.pyw` with `pythonw.exe` so no console window is left open.
- **Console-less launcher:** `cortex.pyw` starts Cortex without a console window. Double-click it if `.pyw` files are associated with Python, or run `pyw cortex.pyw` / `pythonw cortex.pyw`.
- **From a terminal:** `python cortex.py`.

`requirements.txt` currently lists no third-party packages because Cortex uses only the standard library. `run.bat` still runs `pip install -r requirements.txt` every time, so any packages added there later will be downloaded and installed automatically.

### Other platforms

```sh
python cortex.py
```

## How it works

- **Offset range**: hex positions in the file. Both the start and end offset are inclusive, so `0x0` to `0x1F` changes 32 bytes. Selecting a file fills in the whole file by default.
- **Value range**: the minimum and maximum byte values to write, between `0x00` and `0xFF`. Every selected byte becomes a random value in that range. Set both to the same value to overwrite the range with one repeating byte.
- Hex fields accept an optional `0x` prefix (for example `0x1F`, `1F`, or `0xFF_FF`).
- **Settings** (button in the top-right corner) opens a separate settings window:
  - **File size**: choose **Bytes**, **KB**, **MB**, or **GB** for the file size readout (1 KB = 1,024 bytes). This only changes the display; corruption always works in bytes.
  - **Backup**: **Keep a backup of the original (.bak)** is on by default. It copies the file to `<name>.bak` before writing; if that name already exists, Cortex uses `<name>.bak.1`, `.2`, and so on. Turning the backup option off asks for confirmation before overwriting.
  - **Open with**: **Choose program...** picks the program (an `.exe` on Windows) used by **Open**, and **Use default** resets to the system default program.
- Settings apply immediately and are kept for the current session.
- The file size never changes. The UI stays responsive on large files and shows errors in red.
- On Windows the title bar is drawn dark and shows the Cortex name and icon; the main window content itself stays unbranded.
- **View hex** opens a scrollable hex dump of the selected file (16 bytes per row, 512 bytes per page). Use the mouse wheel or drag the scrollbar to scroll through the file, type a hex offset and press **Go** to jump, use **Previous** / **Next** (or Page Up / Page Down) to change pages, and **Refresh** to reload after corrupting the file.
- **Open** launches the file with the system default program, or with the program chosen under **Settings → Open with**.

## Files

- `cortex.py` - core corruption logic and the Tkinter GUI
- `cortex.pyw` - console-less Windows launcher
- `run.bat` - Windows launcher that installs requirements, then starts `cortex.pyw`
- `requirements.txt` - pip requirements (currently none; standard library only)
- `test_cortex.py` - unit tests for the core logic
- `Logo.png`, `Logo.ico` - Cortex logo, used for the window icon and title bar

## Warning

Cortex writes straight to the file you choose. It is meant for copies, test files, and save files you can afford to lose. Backups are on by default for a reason.

## Tests

```sh
python -m unittest -v
```
