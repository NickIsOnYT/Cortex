# Cortex

Cortex is a small, deliberately destructive file corrupter with a Tkinter GUI. Pick a file, choose a hex offset range and a range of byte values, and overwrite the selected bytes in place with random values from that range.

> **Warning:** Cortex writes directly to the file you choose. Use it on copies, test files, or saves you can afford to lose. A backup is kept by default, but keep your own copy of anything important.

## Getting started

Cortex needs **Python 3.10 or newer** with **Tkinter**. It uses only the Python standard library, so there are no extra packages to install.

### Windows

1. Install Python from [python.org](https://www.python.org/downloads/) if you don't already have it. The default installer includes Tkinter; tick **Add python.exe to PATH** during setup.
2. Double-click **`run.bat`**.

`run.bat` finds a suitable Python, checks that Tkinter is available, installs anything listed in `requirements.txt` (currently nothing), and starts Cortex without leaving a console window open.

You can also start Cortex from a terminal with `python cortex.py`, or double-click `cortex.pyw` if `.pyw` files are associated with Python on your machine.

### macOS and Linux

```sh
python cortex.py
```

On Debian or Ubuntu, install Tkinter first if needed:

```sh
sudo apt install python3-tk
```

## How to use Cortex

1. **Choose a file.** Click **Browse...** and pick the file to corrupt. Cortex fills in the whole file as the default range and shows the file size and last offset at the top of the target file card. Empty files cannot be corrupted.
2. **Set the offset range.** Enter a **Start offset** and an **End offset**. Both are inclusive, so `0x0` to `0x1F` changes 32 bytes. Offsets are hexadecimal and accept an optional `0x` prefix; `1F`, `0x1F`, and `0xFF_FF` are all valid.
3. **Set the value range.** Enter a **Min value** and **Max value** between `0x00` and `0xFF`. Every selected byte is replaced with a random value in that range. Set both fields to the same value to fill the range with one repeating byte.
4. **Click Randomize values.** Cortex overwrites the selected bytes in place. The file size never changes.

The status line in the top-left corner shows progress and results. Range summaries and validation messages update as you type, and error messages appear in red.

## Backups and safety

- **Keep a backup of the original (.bak)** is on by default. Before writing, Cortex copies the file to `<name>.bak` in the same folder.
- If that backup name is already taken, Cortex uses `<name>.bak.1`, `<name>.bak.2`, and so on, so older backups are not overwritten.
- If you turn the backup option off, Cortex asks for confirmation before overwriting the file.
- With no backup, corruption cannot be undone.
- Cortex will not close the window while it is still writing to a file.

## Settings

Click **Settings** in the top-right corner to open the settings window. Close it to return to the main window.

- **File size**: choose **Bytes**, **KB**, **MB**, or **GB** for the file size readout (`1 KB = 1,024 bytes`). This only changes how the size is displayed; Cortex always corrupts the exact byte range you enter.
- **Backup**: turn the automatic `.bak` backup on or off.
- **Open with**: **Choose program...** picks the program used by the **Open** button, and **Use default** switches back to the system default program. Choosing a program here does not open the file by itself.

Settings take effect immediately and last until you close Cortex; they are not saved between launches.

## Viewing and opening files

- **View hex** opens a separate window with a scrollable hex dump of the selected file, 16 bytes per row. Use the mouse wheel or the scrollbar to scroll, type an offset and press **Go** to jump, use **Previous** / **Next** or Page Up / Page Down to change pages, and **Refresh** to reload the file after corrupting it. Press **Esc** to close the viewer.
- **Open** launches the selected file with the system default program, or with the program you chose under **Settings → Open with**.

## Technical details

Architecture, internals, launcher details, tests, and development notes live in [TECHNICAL.md](TECHNICAL.md).
