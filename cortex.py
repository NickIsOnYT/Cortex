"""Cortex - a small, deliberately destructive file corrupter.

Pick a file, choose a hex offset range and a hex value range, then replace
each byte in the offset range with a random value from the value range.
"""

from __future__ import annotations

import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox

APP_NAME = "Cortex"
APP_TAGLINE = "File Corrupter"

MIN_BYTE = 0x00
MAX_BYTE = 0xFF
CHUNK_SIZE = 1024 * 1024

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


# ---------------------------------------------------------------------------
# Core logic (no Tk required)
# ---------------------------------------------------------------------------


class RangeError(ValueError):
    """Raised when a requested corruption range is invalid."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class CorruptionResult:
    """Summary of a completed corruption run."""

    bytes_changed: int
    backup_path: Path | None


def parse_hex(text: str) -> int:
    """Parse a hex string with an optional 0x prefix; underscores are allowed."""
    cleaned = text.strip().replace("_", "")
    if cleaned[:2].lower() == "0x":
        cleaned = cleaned[2:]
    if not cleaned:
        raise ValueError("enter a hexadecimal value such as 0x1F")
    if any(character not in _HEX_DIGITS for character in cleaned):
        raise ValueError(f"{text.strip()!r} is not valid hex (use 0-9 and A-F)")
    return int(cleaned, 16)


def validate_ranges(
    file_size: int,
    start: int,
    end: int,
    value_min: int,
    value_max: int,
) -> None:
    """Validate an inclusive offset range and inclusive byte-value range."""
    if file_size <= 0:
        raise RangeError("the file is empty, so there is nothing to corrupt", "file")
    if start < 0:
        raise RangeError("start offset cannot be negative", "start")
    if end < 0:
        raise RangeError("end offset cannot be negative", "end")
    if end < start:
        raise RangeError("end offset must be at least the start offset", "end")
    if start >= file_size:
        raise RangeError(
            f"start offset 0x{start:X} is outside the file "
            f"(last offset is 0x{file_size - 1:X})",
            "start",
        )
    if end >= file_size:
        raise RangeError(
            f"end offset 0x{end:X} is outside the file "
            f"(last offset is 0x{file_size - 1:X})",
            "end",
        )
    if not MIN_BYTE <= value_min <= MAX_BYTE:
        raise RangeError("minimum value must be between 0x00 and 0xFF", "min_value")
    if not MIN_BYTE <= value_max <= MAX_BYTE:
        raise RangeError("maximum value must be between 0x00 and 0xFF", "max_value")
    if value_min > value_max:
        raise RangeError("minimum value must not be greater than the maximum value", "min_value")


def next_backup_path(path: Path) -> Path:
    """Return file.bak, or file.bak.1 / .2 / ... if that name is taken."""
    candidate = path.with_name(f"{path.name}.bak")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.bak.{counter}")
        counter += 1
    return candidate


def _random_chunk(rng: random.Random, count: int, value_min: int, value_max: int) -> bytes:
    if value_min == MIN_BYTE and value_max == MAX_BYTE:
        return rng.randbytes(count)
    if value_min == value_max:
        return bytes((value_min,)) * count
    return bytes(rng.choices(range(value_min, value_max + 1), k=count))


def format_hexdump(data: bytes, base_offset: int = 0) -> str:
    """Format bytes as a classic hex dump, 16 bytes per row."""
    lines: list[str] = []
    for row_start in range(0, len(data), 16):
        row = data[row_start : row_start + 16]
        cells = [f"{byte:02X}" for byte in row]
        left = " ".join(cells[:8])
        right = " ".join(cells[8:])
        hex_columns = f"{left:<23}  {right:<23}"
        ascii_text = "".join(chr(byte) if 0x20 <= byte <= 0x7E else "." for byte in row)
        lines.append(f"{base_offset + row_start:08X}  {hex_columns}  |{ascii_text}|")
    return "\n".join(lines)


SIZE_UNITS: tuple[tuple[str, str], ...] = (
    ("bytes", "Bytes"),
    ("KB", "KB"),
    ("MB", "MB"),
    ("GB", "GB"),
)
_SIZE_DIVISORS = {"KB": 1024, "MB": 1024**2, "GB": 1024**3}


def format_size(size: int, unit: str = "bytes") -> str:
    """Format a byte count for display in bytes, KB, MB, or GB.

    Uses 1 KB = 1,024 bytes. Non-byte units show two decimals, adding more
    decimals only when needed to keep very small non-zero sizes visible.
    """
    if size < 0:
        raise ValueError("size cannot be negative")
    if unit == "bytes":
        return f"{size:,} {'byte' if size == 1 else 'bytes'}"
    if unit not in _SIZE_DIVISORS:
        raise ValueError(f"unknown size unit: {unit}")
    if size == 0:
        return f"0 {unit}"
    value = size / _SIZE_DIVISORS[unit]
    if value < 0.000001:
        return f"<0.000001 {unit}"
    decimals = 2
    while decimals < 6 and round(value, decimals) == 0:
        decimals += 1
    return f"{value:,.{decimals}f} {unit}"


def max_hex_offset(file_size: int, page_size: int) -> int:
    """Return the largest start offset for a hex page, kept row-aligned.

    Offsets stop once the last page fills the window, rounded up to the next
    16-byte row so the final bytes of the file remain visible.
    """
    if file_size <= 0 or page_size <= 0 or file_size <= page_size:
        return 0
    start = file_size - page_size
    aligned = ((start + 15) // 16) * 16
    return min(aligned, file_size - 1)


def corrupt_file(
    path: str | Path,
    start: int,
    end: int,
    value_min: int = MIN_BYTE,
    value_max: int = MAX_BYTE,
    *,
    backup: bool = True,
) -> CorruptionResult:
    """Overwrite bytes ``start..end`` (inclusive) with random values in place.

    The file size never changes. When ``backup`` is true, the original is copied
    to a new ``.bak`` file before any bytes are written.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"file not found: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"not a regular file: {path}")

    file_size = path.stat().st_size
    validate_ranges(file_size, start, end, value_min, value_max)

    backup_path: Path | None = None
    if backup:
        backup_path = next_backup_path(path)
        shutil.copy2(path, backup_path)

    total = end - start + 1
    rng = random.Random()

    with path.open("r+b") as handle:
        handle.seek(start)
        remaining = total
        while remaining > 0:
            count = min(CHUNK_SIZE, remaining)
            handle.write(_random_chunk(rng, count, value_min, value_max))
            remaining -= count

    return CorruptionResult(bytes_changed=total, backup_path=backup_path)


# ---------------------------------------------------------------------------
# User interface
# ---------------------------------------------------------------------------

BG = "#111112"
PANEL = "#19191b"
PANEL_BORDER = "#2c2c30"
FIELD = "#0c0c0d"
FIELD_BORDER = "#37373c"
TEXT = "#f1f1f1"
SUMMARY = "#c8c8cc"
MUTED = "#96969c"
DIM = "#66666d"
PRIMARY_BG = "#3b3b40"
PRIMARY_HOVER = "#48484e"
PRIMARY_ACTIVE = "#303035"
PRIMARY_BUSY_BG = "#2a2a2e"
PRIMARY_TEXT = "#f1f1f1"
PRIMARY_DISABLED_FG = "#77777d"
SECONDARY_BG = "#28282c"
SECONDARY_HOVER = "#343439"
SECONDARY_ACTIVE = "#3f3f45"
ERROR = "#ff7b72"
SUCCESS = TEXT
INFO = SUMMARY
SELECT_BG = "#48484f"

HEX_PAGE_SIZE = 512
HEX_ROW_SIZE = 16
HEX_WHEEL_ROWS = 3

LOGO_PNG = Path(__file__).resolve().with_name("Logo.png")
LOGO_ICO = Path(__file__).resolve().with_name("Logo.ico")

STATUS_COLORS = {
    "neutral": MUTED,
    "info": INFO,
    "success": SUCCESS,
    "error": ERROR,
}


class InputError(ValueError):
    """A validation error tied to a particular widget."""

    def __init__(self, message: str, widget: tk.Widget) -> None:
        super().__init__(message)
        self.widget = widget


def _pick_font(root: tk.Misc, candidates: tuple[str, ...], fallback: str) -> str:
    available = set(tkfont.families(root))
    for candidate in candidates:
        if candidate in available:
            return candidate
    return fallback


def _as_sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    return text[0].upper() + text[1:] + ("" if text.endswith(".") else ".")


def _format_hex(value: int) -> str:
    return f"0x{value:X}"


def _colorref(hex_color: str) -> int:
    """Convert ``#rrggbb`` to the 0x00BBGGRR value Windows expects."""
    red = int(hex_color[1:3], 16)
    green = int(hex_color[3:5], 16)
    blue = int(hex_color[5:7], 16)
    return red | (green << 8) | (blue << 16)


def apply_dark_title_bar(window: tk.Misc) -> None:
    """Ask Windows to draw a window's title bar in dark mode.

    This is best-effort and does nothing on other platforms or older Windows
    versions that do not support the DWM attributes.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        window.update_idletasks()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            wintypes.LPCVOID,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

        hwnd = user32.GetAncestor(window.winfo_id(), 2)  # GA_ROOT
        if not hwnd:
            hwnd = window.winfo_id()

        def set_attribute(attribute: int, value: int) -> bool:
            data = ctypes.c_int(value)
            result = dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data)
            )
            return result == 0

        # Dark mode flag, then caption/text/border colors on Windows 11.
        if not set_attribute(20, 1):
            set_attribute(19, 1)
        set_attribute(35, _colorref(BG))
        set_attribute(36, _colorref(TEXT))
        set_attribute(34, _colorref(PANEL_BORDER))
    except Exception:
        pass


def _hover_button(button: tk.Button, color: str) -> None:
    if str(button.cget("state")) != "disabled":
        button.configure(bg=color)


def _make_small_button(
    parent: tk.Misc,
    ui_font: str,
    text: str,
    command: Callable[[], None],
) -> tk.Button:
    button = tk.Button(
        parent,
        text=text,
        command=command,
        font=(ui_font, 9, "bold"),
        bg=SECONDARY_BG,
        fg=TEXT,
        activebackground=SECONDARY_ACTIVE,
        activeforeground=TEXT,
        disabledforeground=DIM,
        relief="flat",
        bd=0,
        highlightthickness=0,
        padx=11,
        pady=5,
        cursor="hand2",
    )
    button.bind("<Enter>", lambda _event: _hover_button(button, SECONDARY_HOVER))
    button.bind("<Leave>", lambda _event: _hover_button(button, SECONDARY_BG))
    return button


class CortexApp:
    """The Cortex Tk window."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.file_path: Path | None = None
        self.file_size: int | None = None
        self.opener_path: Path | None = None
        self.size_unit = "bytes"
        self._settings_window: SettingsWindow | None = None
        self._hex_window: HexViewer | None = None
        self._busy = False
        self._status_kind = "neutral"
        self._result_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self._setup_fonts()
        self._setup_window()
        self._build_ui()
        self._apply_initial_geometry()
        self._refresh_feedback()
        self._set_status("Ready. Pick a file to corrupt.", "neutral")

    # -- setup -------------------------------------------------------------

    def _setup_fonts(self) -> None:
        self.ui_font = _pick_font(
            self.root,
            ("Segoe UI", "Inter", "Helvetica Neue", "DejaVu Sans", "Arial"),
            "TkDefaultFont",
        )
        self.mono_font = _pick_font(
            self.root,
            ("Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Menlo", "Courier New"),
            "TkFixedFont",
        )

    def _setup_window(self) -> None:
        self.root.title(f"{APP_NAME} - {APP_TAGLINE}")
        self.root.configure(bg=BG)
        self.root.geometry("760x459")
        self.root.minsize(720, 459)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._set_window_icon()
        apply_dark_title_bar(self.root)
        self.root.bind(
            "<Map>", lambda _event: apply_dark_title_bar(self.root), add="+"
        )
        self.root.after(30, lambda: apply_dark_title_bar(self.root))

    @staticmethod
    def _load_logo(max_size: int) -> tk.PhotoImage | None:
        """Load the bundled PNG logo, scaled down to roughly ``max_size``."""
        if not LOGO_PNG.is_file():
            return None
        try:
            image = tk.PhotoImage(file=str(LOGO_PNG))
        except tk.TclError:
            return None
        longest = max(image.width(), image.height())
        factor = max(1, (longest + max_size - 1) // max_size)
        return image.subsample(factor, factor) if factor > 1 else image

    def _set_window_icon(self) -> None:
        if sys.platform == "win32" and LOGO_ICO.is_file():
            try:
                self.root.iconbitmap(default=str(LOGO_ICO))
                return
            except tk.TclError:
                pass
        icon = self._load_logo(256)
        if icon is not None:
            self._window_icon = icon
            try:
                self.root.iconphoto(True, icon)
            except tk.TclError:
                pass

    def _build_ui(self) -> None:
        self.file_var = tk.StringVar()
        self.start_var = tk.StringVar(value="0x0")
        self.end_var = tk.StringVar(value="0x0")
        self.min_var = tk.StringVar(value="0x00")
        self.max_var = tk.StringVar(value="0xFF")
        self.backup_var = tk.BooleanVar(value=True)

        outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both", expand=True, padx=28, pady=22)

        header = tk.Frame(outer, bg=BG)
        header.pack(fill="x", pady=(0, 12))
        header.columnconfigure(0, weight=1)
        self.status_label = tk.Label(
            header,
            text="",
            font=(self.ui_font, 9),
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            wraplength=570,
        )
        self.status_label.grid(row=0, column=0, sticky="w")
        self.settings_button = _make_small_button(
            header, self.ui_font, "Settings", self._on_open_settings
        )
        self.settings_button.grid(row=0, column=1, sticky="e", padx=(12, 0))

        self._build_file_card(outer)
        self._build_range_cards(outer)
        self._build_actions(outer)

        for variable in (self.start_var, self.end_var, self.min_var, self.max_var):
            variable.trace_add("write", self._on_input_changed)

        self.start_entry.bind("<Return>", self._on_randomize)
        self.end_entry.bind("<Return>", self._on_randomize)
        self.min_entry.bind("<Return>", self._on_randomize)
        self.max_entry.bind("<Return>", self._on_randomize)

    def _make_card(self, parent: tk.Misc) -> tuple[tk.Frame, tk.Frame]:
        card = tk.Frame(
            parent,
            bg=PANEL,
            highlightthickness=1,
            highlightbackground=PANEL_BORDER,
        )
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(fill="both", expand=True, padx=18, pady=14)
        return card, inner

    def _make_entry(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        *,
        readonly: bool = False,
    ) -> tk.Entry:
        entry = tk.Entry(
            parent,
            textvariable=variable,
            font=(self.mono_font, 11),
            bg=FIELD,
            fg=TEXT if not readonly else SUMMARY,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=FIELD_BORDER,
            highlightcolor=SUMMARY,
            readonlybackground=FIELD,
            disabledbackground=FIELD,
            disabledforeground=DIM,
            selectbackground=SELECT_BG,
            selectforeground=TEXT,
        )
        if readonly:
            entry.configure(state="readonly")
        return entry

    def _make_browse_button(self, parent: tk.Misc) -> tk.Button:
        button = tk.Button(
            parent,
            text="Browse...",
            command=self._on_browse,
            font=(self.ui_font, 10, "bold"),
            bg=SECONDARY_BG,
            fg=TEXT,
            activebackground=SECONDARY_ACTIVE,
            activeforeground=TEXT,
            disabledforeground=DIM,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=18,
            pady=9,
            cursor="hand2",
        )
        button.bind("<Enter>", lambda _event: _hover_button(button, SECONDARY_HOVER))
        button.bind("<Leave>", lambda _event: _hover_button(button, SECONDARY_BG))
        return button

    def _build_file_card(self, parent: tk.Frame) -> None:
        card, inner = self._make_card(parent)
        card.pack(fill="x")

        top = tk.Frame(inner, bg=PANEL)
        top.pack(fill="x", pady=(0, 8))

        tk.Label(
            top,
            text="TARGET FILE",
            font=(self.mono_font, 9, "bold"),
            fg=MUTED,
            bg=PANEL,
        ).pack(side="left")

        self.file_meta = tk.Label(
            top,
            text="No file selected",
            font=(self.mono_font, 9),
            fg=DIM,
            bg=PANEL,
        )
        self.file_meta.pack(side="right")

        row = tk.Frame(inner, bg=PANEL)
        row.pack(fill="x")

        self.file_entry = self._make_entry(row, self.file_var, readonly=True)
        self.file_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 10))

        self.browse_button = self._make_browse_button(row)
        self.browse_button.pack(side="right")

        tools = tk.Frame(inner, bg=PANEL)
        tools.pack(fill="x", pady=(10, 0))

        self.view_hex_button = _make_small_button(
            tools, self.ui_font, "View hex", self._on_view_hex
        )
        self.view_hex_button.pack(side="left")

        self.open_button = _make_small_button(
            tools, self.ui_font, "Open", self._on_open_file
        )
        self.open_button.pack(side="left", padx=(8, 0))

        for button in (self.view_hex_button, self.open_button):
            button.configure(state="disabled", cursor="arrow")

    def _build_range_cards(self, parent: tk.Frame) -> None:
        cards = tk.Frame(parent, bg=BG)
        cards.pack(fill="x", pady=(14, 0))
        cards.columnconfigure(0, weight=1, uniform="card")
        cards.columnconfigure(1, weight=1, uniform="card")

        offset_card, offset_inner = self._make_card(cards)
        offset_card.grid(row=0, column=0, sticky="nsew", padx=(0, 7))

        value_card, value_inner = self._make_card(cards)
        value_card.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

        # Offset range card
        offset_top = tk.Frame(offset_inner, bg=PANEL)
        offset_top.pack(fill="x")
        tk.Label(
            offset_top,
            text="OFFSET RANGE",
            font=(self.mono_font, 9, "bold"),
            fg=MUTED,
            bg=PANEL,
        ).pack(side="left")
        tk.Label(
            offset_top,
            text="inclusive",
            font=(self.ui_font, 9),
            fg=DIM,
            bg=PANEL,
        ).pack(side="right")

        offset_fields = tk.Frame(offset_inner, bg=PANEL)
        offset_fields.pack(fill="x", pady=(10, 0))
        offset_fields.columnconfigure(0, weight=1, uniform="offset")
        offset_fields.columnconfigure(1, weight=1, uniform="offset")

        self.start_entry, self.end_entry = self._add_field_pair(
            offset_fields,
            ("Start offset", "End offset"),
            (self.start_var, self.end_var),
        )

        self.range_summary = tk.Label(
            offset_inner,
            text="",
            font=(self.ui_font, 9),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self.range_summary.pack(fill="x", pady=(12, 0))

        # Value range card
        value_top = tk.Frame(value_inner, bg=PANEL)
        value_top.pack(fill="x")
        tk.Label(
            value_top,
            text="VALUE RANGE",
            font=(self.mono_font, 9, "bold"),
            fg=MUTED,
            bg=PANEL,
        ).pack(side="left")
        tk.Label(
            value_top,
            text="per byte",
            font=(self.ui_font, 9),
            fg=DIM,
            bg=PANEL,
        ).pack(side="right")

        value_fields = tk.Frame(value_inner, bg=PANEL)
        value_fields.pack(fill="x", pady=(10, 0))
        value_fields.columnconfigure(0, weight=1, uniform="value")
        value_fields.columnconfigure(1, weight=1, uniform="value")

        self.min_entry, self.max_entry = self._add_field_pair(
            value_fields,
            ("Min value", "Max value"),
            (self.min_var, self.max_var),
        )

        self.value_summary = tk.Label(
            value_inner,
            text="",
            font=(self.ui_font, 9),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self.value_summary.pack(fill="x", pady=(12, 0))

    def _add_field_pair(
        self,
        parent: tk.Frame,
        labels: tuple[str, str],
        variables: tuple[tk.StringVar, tk.StringVar],
    ) -> tuple[tk.Entry, tk.Entry]:
        entries: list[tk.Entry] = []
        for column, (label_text, variable) in enumerate(zip(labels, variables)):
            field = tk.Frame(parent, bg=PANEL)
            field.grid(
                row=0,
                column=column,
                sticky="ew",
                padx=(0, 5) if column == 0 else (5, 0),
            )
            tk.Label(
                field,
                text=label_text,
                font=(self.ui_font, 9),
                fg=MUTED,
                bg=PANEL,
                anchor="w",
            ).pack(fill="x", pady=(0, 4))
            entry = self._make_entry(field, variable)
            entry.pack(fill="x", ipady=6)
            entries.append(entry)
        return entries[0], entries[1]

    def _build_actions(self, parent: tk.Frame) -> None:
        actions = tk.Frame(parent, bg=BG)
        actions.pack(fill="x", pady=(18, 0))

        self.random_button = tk.Button(
            actions,
            text="Randomize values",
            command=self._on_randomize,
            font=(self.ui_font, 11, "bold"),
            bg=PRIMARY_BG,
            fg=PRIMARY_TEXT,
            activebackground=PRIMARY_ACTIVE,
            activeforeground=PRIMARY_TEXT,
            disabledforeground=PRIMARY_DISABLED_FG,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=24,
            pady=11,
            cursor="hand2",
        )
        self.random_button.pack(side="right")
        self.random_button.bind(
            "<Enter>", lambda _event: _hover_button(self.random_button, PRIMARY_HOVER)
        )
        self.random_button.bind(
            "<Leave>", lambda _event: _hover_button(self.random_button, PRIMARY_BG)
        )

    # -- helpers -----------------------------------------------------------

    def _apply_initial_geometry(self) -> None:
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        self._base_height = height
        self._fitted_height = height
        self.root.geometry(f"760x{height}")
        self.root.minsize(720, height)

    def _fit_window_height(self) -> None:
        """Grow or shrink the window when a wrapped status line needs more room."""
        if not hasattr(self, "_base_height"):
            return
        try:
            self.root.update_idletasks()
            needed = max(self._base_height, self.root.winfo_reqheight())
            width = self.root.winfo_width()
            current = self.root.winfo_height()
        except tk.TclError:
            return
        if width <= 1:
            return
        if needed > current:
            self.root.geometry(f"{width}x{needed}")
            self._fitted_height = needed
        elif needed < current and current == self._fitted_height:
            self.root.geometry(f"{width}x{needed}")
            self._fitted_height = needed

    def _set_status(self, message: str, kind: str = "neutral") -> None:
        self._status_kind = kind
        self.status_label.configure(text=message, fg=STATUS_COLORS[kind])
        self.root.after_idle(self._fit_window_height)

    def _focus_field(self, widget: tk.Widget) -> None:
        widget.focus_set()
        if isinstance(widget, tk.Entry) and str(widget.cget("state")) == "normal":
            widget.selection_range(0, "end")
            widget.icursor("end")

    def _on_input_changed(self, *_args: object) -> None:
        self._refresh_feedback()
        if not self._busy and self._status_kind != "neutral":
            self._set_status("Ready.", "neutral")

    # -- live summary ------------------------------------------------------

    def _offset_summary(self) -> tuple[str, str]:
        try:
            start = parse_hex(self.start_var.get())
        except ValueError as exc:
            return f"Start offset: {exc}.", ERROR
        try:
            end = parse_hex(self.end_var.get())
        except ValueError as exc:
            return f"End offset: {exc}.", ERROR

        if self.file_path is None:
            return "Select a file to load its offsets.", MUTED
        if self.file_size is None:
            return "The selected file is no longer available.", ERROR
        if self.file_size == 0:
            return "This file is empty; there is nothing to corrupt.", ERROR
        if end < start:
            return "End offset must be at least the start offset.", ERROR
        if start >= self.file_size:
            return (
                f"Start offset is outside the file "
                f"(last offset is {_format_hex(self.file_size - 1)}).",
                ERROR,
            )
        if end >= self.file_size:
            return (
                f"End offset is outside the file "
                f"(last offset is {_format_hex(self.file_size - 1)}).",
                ERROR,
            )
        count = end - start + 1
        return f"{count:,} bytes selected ({_format_hex(start)} to {_format_hex(end)}).", SUMMARY

    def _value_summary(self) -> tuple[str, str]:
        try:
            value_min = parse_hex(self.min_var.get())
        except ValueError as exc:
            return f"Min value: {exc}.", ERROR
        try:
            value_max = parse_hex(self.max_var.get())
        except ValueError as exc:
            return f"Max value: {exc}.", ERROR

        if not MIN_BYTE <= value_min <= MAX_BYTE or not MIN_BYTE <= value_max <= MAX_BYTE:
            return "Values must stay between 0x00 and 0xFF.", ERROR
        if value_min > value_max:
            return "Min value must not be greater than max value.", ERROR
        if value_min == value_max:
            return f"Every selected byte becomes 0x{value_min:02X}.", MUTED
        return f"Random byte values: 0x{value_min:02X} to 0x{value_max:02X}.", MUTED

    def _refresh_feedback(self, *_args: object) -> None:
        offset_text, offset_color = self._offset_summary()
        self.range_summary.configure(text=offset_text, fg=offset_color)
        value_text, value_color = self._value_summary()
        self.value_summary.configure(text=value_text, fg=value_color)

    def _refresh_file_meta(self) -> None:
        if self.file_path is None:
            self.file_size = None
            self.file_meta.configure(text="No file selected", fg=DIM)
        else:
            try:
                if not self.file_path.is_file():
                    raise FileNotFoundError("not a regular file")
                size = self.file_path.stat().st_size
            except OSError:
                self.file_size = None
                self.file_meta.configure(text="File unavailable", fg=ERROR)
            else:
                self.file_size = size
                if size == 0:
                    self.file_meta.configure(
                        text=f"Empty file  ·  {format_size(0, self.size_unit)}",
                        fg=ERROR,
                    )
                else:
                    self.file_meta.configure(
                        text=(
                            f"{format_size(size, self.size_unit)}"
                            f"  ·  last offset {_format_hex(size - 1)}"
                        ),
                        fg=MUTED,
                    )
        self._update_file_action_state()

    # -- settings ----------------------------------------------------------

    def set_size_unit(self, unit: str) -> None:
        if unit not in dict(SIZE_UNITS):
            raise ValueError(f"unknown size unit: {unit}")
        if unit == self.size_unit:
            return
        self.size_unit = unit
        self._refresh_file_meta()

    def _on_open_settings(self) -> None:
        if self._busy:
            return
        if self._settings_window is not None:
            try:
                still_open = bool(self._settings_window.winfo_exists())
            except tk.TclError:
                still_open = False
            if still_open:
                self._settings_window.lift()
                self._settings_window.focus_set()
                return
            self._settings_window = None

        self._settings_window = SettingsWindow(self)

    # -- file tools --------------------------------------------------------

    def _update_file_action_state(self) -> None:
        ready = self.file_path is not None and self.file_size is not None and not self._busy
        state = "normal" if ready else "disabled"
        cursor = "hand2" if ready else "arrow"
        for button in (self.view_hex_button, self.open_button):
            button.configure(state=state, bg=SECONDARY_BG, cursor=cursor)

    def _selected_file_for_action(self) -> Path | None:
        if self._busy:
            return None
        if self.file_path is None:
            self._set_status("Choose a file first.", "error")
            self.browse_button.focus_set()
            return None
        self._refresh_file_meta()
        self._refresh_feedback()
        if self.file_size is None:
            self._set_status(
                "The selected file is no longer available. Choose it again.",
                "error",
            )
            self.browse_button.focus_set()
            return None
        return self.file_path

    def _on_view_hex(self) -> None:
        path = self._selected_file_for_action()
        if path is None:
            return

        if self._hex_window is not None:
            try:
                still_open = bool(self._hex_window.winfo_exists())
            except tk.TclError:
                still_open = False
            if not still_open:
                self._hex_window = None
            elif self._hex_window.path == path:
                self._hex_window.refresh()
                self._hex_window.lift()
                self._hex_window.focus_set()
                return
            else:
                self._hex_window.destroy()
                self._hex_window = None

        self._hex_window = HexViewer(
            self.root,
            path,
            ui_font=self.ui_font,
            mono_font=self.mono_font,
        )

    def _on_open_file(self) -> None:
        path = self._selected_file_for_action()
        if path is None:
            return
        if self.opener_path is not None:
            self._launch_file(path, self.opener_path)
        else:
            self._launch_default_file(path)

    def _launch_file(self, path: Path, program: Path) -> None:
        try:
            subprocess.Popen([str(program), str(path)], cwd=str(path.parent))
        except OSError as exc:
            self._set_status(f"Could not open {path.name} with {program.name}: {exc}", "error")
            return
        self._set_status(f"Opened {path.name} with {program.name}.", "info")

    def _launch_default_file(self, path: Path) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(str(path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)], cwd=str(path.parent))
            else:
                subprocess.Popen(["xdg-open", str(path)], cwd=str(path.parent))
        except OSError as exc:
            self._set_status(f"Could not open {path.name}: {exc}", "error")
            return
        self._set_status(f"Opened {path.name} with the system default program.", "info")

    # -- file selection ----------------------------------------------------

    def _on_browse(self) -> None:
        if self._busy:
            return
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="Choose a file to corrupt",
            filetypes=[("All files", "*.*")],
        )
        if selected:
            self._select_file(Path(selected))

    def _select_file(self, path: Path) -> None:
        try:
            if not path.is_file():
                raise FileNotFoundError("not a regular file")
            size = path.stat().st_size
        except OSError as exc:
            self._set_status(f"Could not open that file: {exc}", "error")
            return

        self.file_path = path
        self.file_var.set(str(path))
        self.root.after_idle(lambda: self.file_entry.xview_moveto(1.0))
        self._refresh_file_meta()

        self.start_var.set("0x0")
        self.end_var.set(_format_hex(size - 1) if size > 0 else "0x0")
        self._refresh_feedback()
        self._set_status(
            f"Loaded {path.name}. Adjust the range, then hit Randomize values.",
            "info",
        )
        self._focus_field(self.start_entry)

    # -- corruption --------------------------------------------------------

    def _read_hex(self, variable: tk.StringVar, label: str, widget: tk.Widget) -> int:
        try:
            return parse_hex(variable.get())
        except ValueError as exc:
            raise InputError(f"{label}: {exc}.", widget) from exc

    def _collect_inputs(self) -> tuple[Path, int, int, int, int]:
        if self.file_path is None:
            raise InputError("Choose a file to corrupt first.", self.browse_button)
        if self.file_size is None:
            raise InputError(
                "The selected file is no longer available. Choose it again.",
                self.browse_button,
            )

        start = self._read_hex(self.start_var, "Start offset", self.start_entry)
        end = self._read_hex(self.end_var, "End offset", self.end_entry)
        value_min = self._read_hex(self.min_var, "Min value", self.min_entry)
        value_max = self._read_hex(self.max_var, "Max value", self.max_entry)

        widgets = {
            "file": self.browse_button,
            "start": self.start_entry,
            "end": self.end_entry,
            "min_value": self.min_entry,
            "max_value": self.max_entry,
        }
        try:
            validate_ranges(self.file_size, start, end, value_min, value_max)
        except RangeError as exc:
            widget = widgets.get(exc.field or "", self.end_entry)
            raise InputError(_as_sentence(str(exc)), widget) from exc

        return self.file_path, start, end, value_min, value_max

    def _on_randomize(self, _event: object = None) -> None:
        if self._busy:
            return

        try:
            path, start, end, value_min, value_max = self._collect_inputs()
        except InputError as exc:
            self._set_status(str(exc), "error")
            self._focus_field(exc.widget)
            return

        count = end - start + 1
        make_backup = bool(self.backup_var.get())

        if not make_backup:
            confirmed = messagebox.askyesno(
                title="Corrupt without a backup?",
                message=(
                    f"Overwrite {count:,} bytes in \"{path.name}\" without saving a backup?\n\n"
                    "This cannot be undone."
                ),
                parent=self.root,
                icon="warning",
                default="no",
            )
            if not confirmed:
                self._set_status("Cancelled. Nothing was changed.", "neutral")
                return

        self._set_busy(True)
        backup_note = "with a backup" if make_backup else "without a backup"
        self._set_status(f"Corrupting {count:,} bytes in {path.name} {backup_note}...", "info")

        def worker() -> None:
            try:
                result = corrupt_file(
                    path,
                    start,
                    end,
                    value_min,
                    value_max,
                    backup=make_backup,
                )
            except Exception as exc:  # noqa: BLE001 - reported in the UI
                self._result_queue.put(("error", exc))
            else:
                self._result_queue.put(("ok", result))

        threading.Thread(target=worker, name="cortex-corrupt", daemon=True).start()
        self.root.after(60, self._poll_job)

    def _poll_job(self) -> None:
        try:
            outcome, payload = self._result_queue.get_nowait()
        except queue.Empty:
            self.root.after(60, self._poll_job)
            return

        self._set_busy(False)
        self._refresh_file_meta()
        self._refresh_feedback()

        if outcome == "ok" and isinstance(payload, CorruptionResult):
            name = self.file_path.name if self.file_path is not None else "the file"
            message = f"Corrupted {payload.bytes_changed:,} bytes in {name}."
            if payload.backup_path is not None:
                message += f" Backup saved as {payload.backup_path.name}."
            self._set_status(message, "success")
            return

        if isinstance(payload, RangeError):
            message = _as_sentence(str(payload))
        elif isinstance(payload, OSError):
            message = f"Could not corrupt the file: {payload}"
        else:
            message = f"Something went wrong: {payload}"
        self._set_status(message, "error")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"

        for entry in (self.start_entry, self.end_entry, self.min_entry, self.max_entry):
            entry.configure(state=state)
        self.browse_button.configure(
            state=state,
            bg=SECONDARY_BG if not busy else SECONDARY_ACTIVE,
            cursor="arrow" if busy else "hand2",
        )
        self.settings_button.configure(
            state=state,
            bg=SECONDARY_BG if not busy else SECONDARY_ACTIVE,
            cursor="arrow" if busy else "hand2",
        )
        self.random_button.configure(
            state=state,
            text="Corrupting..." if busy else "Randomize values",
            bg=PRIMARY_BG if not busy else PRIMARY_BUSY_BG,
            cursor="arrow" if busy else "hand2",
        )
        self._update_file_action_state()

    def _on_close(self) -> None:
        if self._busy:
            messagebox.showinfo(
                title="Still corrupting",
                message="Cortex is still writing to the file. Hold on a moment.",
                parent=self.root,
            )
            return
        self.root.destroy()


class SettingsWindow(tk.Toplevel):
    """Modal settings dialog for Cortex."""

    def __init__(self, app: CortexApp) -> None:
        super().__init__(app.root)
        self.app = app
        self._ui_font = app.ui_font
        self._mono_font = app.mono_font
        self._size_unit_buttons: dict[str, tk.Button] = {}

        self.title(f"{APP_NAME} - Settings")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(app.root)
        self._build_ui()
        self._sync_opener()

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _event: self._close())
        self.bind("<Map>", lambda _event: apply_dark_title_bar(self), add="+")

        self._center_over(app.root)
        apply_dark_title_bar(self)
        self.after(30, lambda: apply_dark_title_bar(self))
        self.lift()
        self.focus_set()
        self.after_idle(self._grab)

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True, padx=22, pady=20)

        tk.Label(
            outer,
            text="Settings",
            font=(self._ui_font, 15, "bold"),
            fg=TEXT,
            bg=BG,
            anchor="w",
        ).pack(fill="x", pady=(0, 12))

        self._build_size_card(outer)
        self._build_backup_card(outer)
        self._build_opener_card(outer)

        footer = tk.Frame(outer, bg=BG)
        footer.pack(fill="x", pady=(2, 0))
        self.feedback_label = tk.Label(
            footer,
            text="",
            font=(self._ui_font, 9),
            fg=MUTED,
            bg=BG,
            anchor="w",
            justify="left",
            wraplength=300,
        )
        self.feedback_label.pack(side="left", fill="x", expand=True)
        self.close_button = tk.Button(
            footer,
            text="Close",
            command=self._close,
            font=(self._ui_font, 10, "bold"),
            bg=PRIMARY_BG,
            fg=PRIMARY_TEXT,
            activebackground=PRIMARY_ACTIVE,
            activeforeground=PRIMARY_TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=20,
            pady=7,
            cursor="hand2",
        )
        self.close_button.pack(side="right")
        self.close_button.bind(
            "<Enter>", lambda _event: _hover_button(self.close_button, PRIMARY_HOVER)
        )
        self.close_button.bind(
            "<Leave>", lambda _event: _hover_button(self.close_button, PRIMARY_BG)
        )

    def _add_card(self, parent: tk.Misc, title: str) -> tk.Frame:
        card = tk.Frame(
            parent,
            bg=PANEL,
            highlightthickness=1,
            highlightbackground=PANEL_BORDER,
        )
        card.pack(fill="x", pady=(0, 12))
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(fill="both", expand=True, padx=16, pady=12)
        tk.Label(
            inner,
            text=title,
            font=(self._mono_font, 9, "bold"),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).pack(fill="x")
        return inner

    def _build_size_card(self, parent: tk.Misc) -> None:
        section = self._add_card(parent, "FILE SIZE")
        tk.Label(
            section,
            text="Show the file size readout in:",
            font=(self._ui_font, 9),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).pack(fill="x", pady=(6, 8))

        units = tk.Frame(section, bg=PANEL)
        units.pack(fill="x")
        for unit, label in SIZE_UNITS:
            button = self._make_unit_button(units, unit, label)
            button.pack(side="left", padx=(0, 6))
            self._size_unit_buttons[unit] = button
        self._update_unit_buttons()

        tk.Label(
            section,
            text="1 KB = 1,024 bytes. Corruption always works in bytes.",
            font=(self._ui_font, 9),
            fg=DIM,
            bg=PANEL,
            anchor="w",
        ).pack(fill="x", pady=(8, 0))

    def _build_backup_card(self, parent: tk.Misc) -> None:
        section = self._add_card(parent, "BACKUP")
        self.backup_check = tk.Checkbutton(
            section,
            text="Keep a backup of the original (.bak)",
            variable=self.app.backup_var,
            font=(self._ui_font, 10),
            bg=PANEL,
            fg=TEXT,
            activebackground=PANEL,
            activeforeground=TEXT,
            disabledforeground=DIM,
            selectcolor=FIELD,
            highlightthickness=0,
            bd=0,
            anchor="w",
            cursor="hand2",
        )
        self.backup_check.pack(fill="x", pady=(6, 6))

        tk.Label(
            section,
            text=(
                "Copies the file to <name>.bak (then .bak.1, .bak.2, ...) before "
                "writing. When off, Cortex asks for confirmation before overwriting."
            ),
            font=(self._ui_font, 9),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
            justify="left",
            wraplength=400,
        ).pack(fill="x")

    def _build_opener_card(self, parent: tk.Misc) -> None:
        section = self._add_card(parent, "OPEN WITH")
        tk.Label(
            section,
            text="Program used by the Open button:",
            font=(self._ui_font, 9),
            fg=MUTED,
            bg=PANEL,
            anchor="w",
        ).pack(fill="x", pady=(6, 4))

        self.opener_label = tk.Label(
            section,
            text="",
            font=(self._mono_font, 9),
            fg=SUMMARY,
            bg=PANEL,
            anchor="w",
            justify="left",
            wraplength=400,
        )
        self.opener_label.pack(fill="x")

        buttons = tk.Frame(section, bg=PANEL)
        buttons.pack(fill="x", pady=(10, 0))
        self.choose_program_button = _make_small_button(
            buttons, self._ui_font, "Choose program...", self._on_choose_program
        )
        self.choose_program_button.pack(side="left")
        self.use_default_button = _make_small_button(
            buttons, self._ui_font, "Use default", self._on_use_default
        )
        self.use_default_button.pack(side="left", padx=(8, 0))

    def _make_unit_button(
        self, parent: tk.Misc, unit: str, label: str
    ) -> tk.Button:
        button = tk.Button(
            parent,
            text=label,
            command=lambda: self._on_unit_selected(unit),
            font=(self._ui_font, 9, "bold"),
            bg=SECONDARY_BG,
            fg=MUTED,
            activebackground=SECONDARY_ACTIVE,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=12,
            pady=5,
            cursor="hand2",
        )
        button.bind(
            "<Enter>", lambda _event: self._hover_unit_button(unit, True)
        )
        button.bind(
            "<Leave>", lambda _event: self._hover_unit_button(unit, False)
        )
        return button

    def _hover_unit_button(self, unit: str, entering: bool) -> None:
        if unit == self.app.size_unit:
            return
        self._size_unit_buttons[unit].configure(
            bg=SECONDARY_HOVER if entering else SECONDARY_BG
        )

    def _update_unit_buttons(self) -> None:
        for unit, button in self._size_unit_buttons.items():
            selected = unit == self.app.size_unit
            button.configure(
                bg=PRIMARY_BG if selected else SECONDARY_BG,
                fg=TEXT if selected else MUTED,
                activebackground=PRIMARY_ACTIVE if selected else SECONDARY_ACTIVE,
            )

    def _on_unit_selected(self, unit: str) -> None:
        if unit == self.app.size_unit:
            return
        self.app.set_size_unit(unit)
        self._update_unit_buttons()

    def _sync_opener(self) -> None:
        if self.app.opener_path is None:
            self.opener_label.configure(text="System default")
            self.use_default_button.configure(
                state="disabled", bg=SECONDARY_BG, cursor="arrow"
            )
        else:
            self.opener_label.configure(text=str(self.app.opener_path))
            self.use_default_button.configure(
                state="normal", bg=SECONDARY_BG, cursor="hand2"
            )

    def _set_feedback(self, text: str, color: str = MUTED) -> None:
        self.feedback_label.configure(text=text, fg=color)

    def _on_choose_program(self) -> None:
        if sys.platform == "win32":
            filetypes = [("Programs", "*.exe"), ("All files", "*.*")]
        else:
            filetypes = [("All files", "*.*")]
        current = self.app.opener_path
        if current is not None and current.parent.is_dir():
            initial_dir = current.parent
        else:
            initial_dir = Path.home()

        selected = filedialog.askopenfilename(
            parent=self,
            title="Choose a program to open files with",
            initialdir=str(initial_dir),
            filetypes=filetypes,
        )
        if not selected:
            return

        program = Path(selected)
        if not program.is_file():
            self._set_feedback("That program could not be found.", ERROR)
            return
        self.app.opener_path = program
        self._sync_opener()
        self._set_feedback(f"Open will use {program.name}.", MUTED)
        self.app._set_status(f"Open will use {program.name}.", "info")

    def _on_use_default(self) -> None:
        if self.app.opener_path is None:
            return
        self.app.opener_path = None
        self._sync_opener()
        self._set_feedback("Using the system default program.", MUTED)
        self.app._set_status("Files will open with the system default program.", "info")

    def _center_over(self, master: tk.Misc) -> None:
        self.update_idletasks()
        width = self.winfo_reqwidth()
        height = self.winfo_reqheight()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"+{x}+{y}")

    def _grab(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _close(self) -> None:
        if self.app._settings_window is self:
            self.app._settings_window = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class _HexScrollbar(tk.Canvas):
    """A slim scrollbar drawn on a canvas so it matches the dark UI."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        command: Callable[[int], None],
        width: int = 14,
        pad: int = 3,
        min_thumb: int = 28,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=1,
            bg=FIELD,
            highlightthickness=0,
            bd=0,
            cursor="arrow",
        )
        self._command = command
        self._pad = pad
        self._min_thumb = min_thumb
        self._maximum = 0
        self._value = 0
        self._page = 1
        self._visible = 1.0
        self._thumb_top = 0.0
        self._thumb_bottom = 0.0
        self._drag_y: int | None = None
        self._drag_value = 0
        self._hover = False

        self.bind("<Configure>", lambda _event: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)

    def set_view(
        self, offset: int, maximum: int, page: int, visible: float
    ) -> None:
        self._maximum = max(0, maximum)
        self._value = max(0, min(offset, self._maximum))
        self._page = max(1, page)
        self._visible = max(0.0, min(1.0, visible))
        self.configure(cursor="hand2" if self._maximum > 0 else "arrow")
        self._redraw()

    def _thumb_height(self, height: int) -> int:
        if self._maximum <= 0:
            return height
        return max(self._min_thumb, min(height, round(height * self._visible)))

    def _redraw(self) -> None:
        self.delete("all")
        height = max(1, self.winfo_height())
        width = max(1, self.winfo_width())
        thumb_height = self._thumb_height(height)
        travel = max(0, height - thumb_height)
        ratio = self._value / self._maximum if self._maximum > 0 else 0.0
        top = round(ratio * travel)
        self._thumb_top = top
        self._thumb_bottom = top + thumb_height

        if self._maximum <= 0:
            color = "#26262a"
        elif self._drag_y is not None or self._hover:
            color = PRIMARY_HOVER
        else:
            color = PRIMARY_BG
        left = self._pad
        right = max(left + 2, width - self._pad)
        self.create_rectangle(
            left,
            top + self._pad,
            right,
            top + thumb_height - self._pad,
            fill=color,
            outline="",
        )

    def _on_enter(self, _event: object) -> None:
        self._hover = True
        self._redraw()

    def _on_leave(self, _event: object) -> None:
        self._hover = False
        self._redraw()

    def _on_press(self, event: tk.Event) -> str:
        if self._maximum <= 0:
            return "break"
        if self._thumb_top <= event.y <= self._thumb_bottom:
            self._drag_y = event.y
            self._drag_value = self._value
        elif event.y < self._thumb_top:
            self._command(max(0, self._value - self._page))
        else:
            self._command(min(self._maximum, self._value + self._page))
        self._redraw()
        return "break"

    def _on_drag(self, event: tk.Event) -> str:
        if self._drag_y is None or self._maximum <= 0:
            return "break"
        height = max(1, self.winfo_height())
        travel = max(1, height - self._thumb_height(height))
        delta = event.y - self._drag_y
        target = self._drag_value + round(delta / travel * self._maximum)
        self._command(max(0, min(self._maximum, target)))
        return "break"

    def _on_release(self, _event: object) -> str:
        self._drag_y = None
        self._redraw()
        return "break"


class HexViewer(tk.Toplevel):
    """A compact, paged hex dump window for one file."""

    def __init__(
        self,
        master: tk.Misc,
        path: Path,
        *,
        ui_font: str,
        mono_font: str,
        page_size: int = HEX_PAGE_SIZE,
    ) -> None:
        super().__init__(master)
        self.path = path
        self.page_size = page_size
        self.offset = 0
        self.file_size = 0
        self.max_offset = 0
        self._ui_font = ui_font
        self._mono_font = mono_font

        self.title(f"Hex view - {path.name}")
        self.configure(bg=BG)
        self.resizable(False, False)
        self._build_ui()

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Prior>", self._on_previous)
        self.bind("<Next>", self._on_next)
        self.bind("<MouseWheel>", self._on_mousewheel)
        self.bind("<Button-4>", self._on_mousewheel)
        self.bind("<Button-5>", self._on_mousewheel)
        self.bind("<Map>", lambda _event: apply_dark_title_bar(self), add="+")

        self.refresh()
        self._center_over(master)
        apply_dark_title_bar(self)
        self.after(30, lambda: apply_dark_title_bar(self))
        self.lift()
        self.focus_set()

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True, padx=20, pady=16)

        top = tk.Frame(outer, bg=BG)
        top.pack(fill="x")
        tk.Label(
            top,
            text="OFFSET (HEX)",
            font=(self._mono_font, 9, "bold"),
            fg=MUTED,
            bg=BG,
        ).pack(side="left")

        self.offset_var = tk.StringVar(value="0x0")
        self.offset_entry = tk.Entry(
            top,
            textvariable=self.offset_var,
            width=12,
            font=(self._mono_font, 10),
            bg=FIELD,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=FIELD_BORDER,
            highlightcolor=SUMMARY,
            selectbackground=SELECT_BG,
            selectforeground=TEXT,
        )
        self.offset_entry.pack(side="left", padx=(10, 8), ipady=5)
        self.offset_entry.bind("<Return>", self._on_go)

        self.go_button = _make_small_button(top, self._ui_font, "Go", self._on_go)
        self.go_button.pack(side="left")
        self.refresh_button = _make_small_button(top, self._ui_font, "Refresh", self.refresh)
        self.refresh_button.pack(side="left", padx=(8, 0))

        tk.Label(
            top,
            text=f"{self.page_size}-byte pages",
            font=(self._ui_font, 9),
            fg=DIM,
            bg=BG,
        ).pack(side="right")

        text_frame = tk.Frame(
            outer,
            bg=FIELD,
            highlightthickness=1,
            highlightbackground=FIELD_BORDER,
        )
        text_frame.pack(fill="both", expand=True, pady=(12, 0))

        self.scrollbar = _HexScrollbar(text_frame, command=self._on_scrollbar)
        self.scrollbar.pack(side="right", fill="y")

        self.text = tk.Text(
            text_frame,
            width=80,
            height=32,
            font=(self._mono_font, 10),
            bg=FIELD,
            fg=SUMMARY,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=12,
            pady=10,
            wrap="none",
            selectbackground=SELECT_BG,
            selectforeground=TEXT,
            cursor="arrow",
        )
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("muted", foreground=MUTED)
        self.text.configure(state="disabled")
        self.text.bind("<Button-1>", lambda _event: self.text.focus_set())

        bottom = tk.Frame(outer, bg=BG)
        bottom.pack(fill="x", pady=(12, 0))

        self.info_label = tk.Label(
            bottom,
            text="",
            font=(self._ui_font, 9),
            fg=MUTED,
            bg=BG,
            anchor="w",
        )
        self.info_label.pack(side="left", fill="x", expand=True)

        self.next_button = _make_small_button(
            bottom, self._ui_font, "Next", self._on_next
        )
        self.next_button.pack(side="right")
        self.previous_button = _make_small_button(
            bottom, self._ui_font, "Previous", self._on_previous
        )
        self.previous_button.pack(side="right", padx=(0, 8))

    def _center_over(self, master: tk.Misc) -> None:
        self.update_idletasks()
        width = self.winfo_reqwidth()
        height = self.winfo_reqheight()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - width) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - height) // 2)
        self.geometry(f"+{x}+{y}")

    def _set_info(self, text: str, color: str = MUTED) -> None:
        self.info_label.configure(text=text, fg=color)

    def _set_text(self, content: str, *, muted: bool = False) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if muted:
            self.text.insert("1.0", content, ("muted",))
        else:
            self.text.insert("1.0", content)
        self.text.configure(state="disabled")
        self.text.yview_moveto(0.0)

    def _update_nav(self, *, previous: bool, next_: bool) -> None:
        for button, enabled in (
            (self.previous_button, previous),
            (self.next_button, next_),
        ):
            button.configure(
                state="normal" if enabled else "disabled",
                bg=SECONDARY_BG,
                cursor="hand2" if enabled else "arrow",
            )

    def refresh(self) -> None:
        """Reload the current page from disk."""
        self._load(self.offset)

    def _on_go(self, _event: object = None) -> None:
        try:
            target = parse_hex(self.offset_var.get())
        except ValueError as exc:
            self._set_info(f"Offset: {exc}.", ERROR)
            self.offset_entry.focus_set()
            self.offset_entry.selection_range(0, "end")
            return
        self._load(target)

    def _on_previous(self, _event: object = None) -> None:
        if self.offset > 0:
            self._load(max(0, self.offset - self.page_size))

    def _on_next(self, _event: object = None) -> None:
        if self.offset < self.max_offset:
            self._load(min(self.max_offset, self.offset + self.page_size))

    def _on_scrollbar(self, target: int) -> None:
        self._scroll_to(target)

    def _on_mousewheel(self, event: tk.Event) -> str:
        if getattr(event, "num", None) == 4:
            rows = -HEX_WHEEL_ROWS
        elif getattr(event, "num", None) == 5:
            rows = HEX_WHEEL_ROWS
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return "break"
            rows = -HEX_WHEEL_ROWS if delta > 0 else HEX_WHEEL_ROWS
            rows *= max(1, abs(delta) // 120)
        self._scroll_rows(rows)
        return "break"

    def _scroll_rows(self, rows: int) -> None:
        if self.file_size <= 0 or self.max_offset <= 0:
            return
        if rows > 0 and self.offset >= self.max_offset:
            return
        if rows < 0 and self.offset <= 0:
            return
        self._scroll_to(self.offset + rows * HEX_ROW_SIZE)

    def _scroll_to(self, target: int) -> None:
        if self.file_size <= 0 or self.max_offset <= 0:
            return
        target = max(0, min(self.max_offset, target))
        target = (target // HEX_ROW_SIZE) * HEX_ROW_SIZE
        if target == self.offset:
            return
        self._load(target)

    def _reset_scrollbar(self) -> None:
        self.max_offset = 0
        self.scrollbar.set_view(0, 0, self.page_size, 1.0)

    def _load(self, offset: int) -> None:
        try:
            if not self.path.is_file():
                raise FileNotFoundError("file not found")
            size = self.path.stat().st_size
            if size == 0:
                self.file_size = 0
                self.offset = 0
                self.offset_var.set("0x0")
                self._reset_scrollbar()
                self._set_text("(This file is empty.)", muted=True)
                self._set_info("Empty file - nothing to show.", MUTED)
                self._update_nav(previous=False, next_=False)
                return
            if offset < 0 or offset >= size:
                self._set_info(
                    f"Offset is outside the file (last offset is 0x{size - 1:X}).",
                    ERROR,
                )
                self.offset_entry.focus_set()
                self.offset_entry.selection_range(0, "end")
                return
            with self.path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read(self.page_size)
        except OSError as exc:
            self.file_size = 0
            self._reset_scrollbar()
            self._set_text(f"Could not read this file.\n\n{exc}", muted=True)
            self._set_info(f"Could not read the file: {exc}", ERROR)
            self._update_nav(previous=False, next_=False)
            return

        self.file_size = size
        self.offset = offset
        self.max_offset = max_hex_offset(size, self.page_size)
        self.offset_var.set(_format_hex(offset))
        self.scrollbar.set_view(
            min(offset, self.max_offset),
            self.max_offset,
            self.page_size,
            self.page_size / size,
        )
        if not chunk:
            self._set_text("(No bytes could be read.)", muted=True)
            self._set_info("No bytes could be read from this offset.", ERROR)
            self._update_nav(previous=offset > 0, next_=False)
            return

        self._set_text(format_hexdump(chunk, offset))
        last = offset + len(chunk) - 1
        self._set_info(
            f"Showing {_format_hex(offset)} to {_format_hex(last)} "
            f"of {_format_hex(size)} ({len(chunk):,} bytes).",
            MUTED,
        )
        self._update_nav(
            previous=offset > 0,
            next_=offset < self.max_offset,
        )


def main() -> int:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Cortex needs a graphical display to run: {exc}", file=sys.stderr)
        return 1
    CortexApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
