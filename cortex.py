"""Cortex - a small, deliberately destructive file corrupter.

Pick a file, choose a hex offset range and a hex value range, then replace
each byte in the offset range with a random value from the value range.
"""

from __future__ import annotations

import queue
import random
import shutil
import sys
import threading
import tkinter as tk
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

BG = "#0e1016"
PANEL = "#171a23"
PANEL_BORDER = "#282d3b"
FIELD = "#0b0d12"
FIELD_BORDER = "#343a4d"
TEXT = "#f3f5fa"
SUMMARY = "#cfd6e6"
MUTED = "#8d95aa"
DIM = "#5f677c"
ACCENT = "#ff5f56"
ACCENT_HOVER = "#ff7a72"
ACCENT_ACTIVE = "#e84b43"
ACCENT_TEXT = "#210908"
SUCCESS = "#7ee787"
ERROR = "#ff8b84"
INFO = "#8ab4ff"
BROWSE_BG = "#252a38"
BROWSE_HOVER = "#303749"
BROWSE_ACTIVE = "#3a4258"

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


class CortexApp:
    """The Cortex Tk window."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.file_path: Path | None = None
        self.file_size: int | None = None
        self._busy = False
        self._status_kind = "neutral"
        self._result_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self._setup_fonts()
        self._setup_window()
        self._build_ui()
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
        self.root.geometry("760x552")
        self.root.minsize(720, 548)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        self.file_var = tk.StringVar()
        self.start_var = tk.StringVar(value="0x0")
        self.end_var = tk.StringVar(value="0x0")
        self.min_var = tk.StringVar(value="0x00")
        self.max_var = tk.StringVar(value="0xFF")
        self.backup_var = tk.BooleanVar(value=True)

        outer = tk.Frame(self.root, bg=BG)
        outer.pack(fill="both", expand=True, padx=28, pady=24)

        self._build_header(outer)
        self._build_file_card(outer)
        self._build_range_cards(outer)
        self._build_actions(outer)

        self.status_label = tk.Label(
            outer,
            text="",
            font=(self.ui_font, 9),
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            wraplength=680,
        )
        self.status_label.pack(fill="x", pady=(14, 0))

        for variable in (self.start_var, self.end_var, self.min_var, self.max_var):
            variable.trace_add("write", self._on_input_changed)

        self.start_entry.bind("<Return>", self._on_randomize)
        self.end_entry.bind("<Return>", self._on_randomize)
        self.min_entry.bind("<Return>", self._on_randomize)
        self.max_entry.bind("<Return>", self._on_randomize)

    def _build_header(self, parent: tk.Frame) -> None:
        header = tk.Frame(parent, bg=BG)
        header.pack(fill="x")

        tk.Label(
            header,
            text=APP_NAME.upper(),
            font=(self.ui_font, 30, "bold"),
            fg=TEXT,
            bg=BG,
        ).pack(side="left")

        tk.Label(
            header,
            text="FILE CORRUPTER",
            font=(self.mono_font, 9, "bold"),
            fg=ACCENT,
            bg="#2b1518",
            padx=9,
            pady=4,
        ).pack(side="left", padx=(12, 0), pady=(15, 0))

        tk.Label(
            parent,
            text="Pick a file, choose a hex range, and randomize its bytes in place.",
            font=(self.ui_font, 10),
            fg=MUTED,
            bg=BG,
            anchor="w",
        ).pack(fill="x", pady=(2, 18))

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
            highlightcolor=ACCENT,
            readonlybackground=FIELD,
            disabledbackground=FIELD,
            disabledforeground=DIM,
            selectbackground="#3b4b72",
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
            bg=BROWSE_BG,
            fg=TEXT,
            activebackground=BROWSE_ACTIVE,
            activeforeground=TEXT,
            disabledforeground=DIM,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=18,
            pady=9,
            cursor="hand2",
        )
        button.bind("<Enter>", lambda _event: self._hover(button, BROWSE_HOVER))
        button.bind("<Leave>", lambda _event: self._hover(button, BROWSE_BG))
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

        self.backup_check = tk.Checkbutton(
            actions,
            text="Keep a backup of the original (.bak)",
            variable=self.backup_var,
            font=(self.ui_font, 10),
            bg=BG,
            fg=TEXT,
            activebackground=BG,
            activeforeground=TEXT,
            disabledforeground=DIM,
            selectcolor=FIELD,
            highlightthickness=0,
            bd=0,
            anchor="w",
            cursor="hand2",
        )
        self.backup_check.pack(side="left")

        self.random_button = tk.Button(
            actions,
            text="Randomize values",
            command=self._on_randomize,
            font=(self.ui_font, 11, "bold"),
            bg=ACCENT,
            fg=ACCENT_TEXT,
            activebackground=ACCENT_ACTIVE,
            activeforeground=ACCENT_TEXT,
            disabledforeground="#7a4b48",
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=24,
            pady=11,
            cursor="hand2",
        )
        self.random_button.pack(side="right")
        self.random_button.bind(
            "<Enter>", lambda _event: self._hover(self.random_button, ACCENT_HOVER)
        )
        self.random_button.bind(
            "<Leave>", lambda _event: self._hover(self.random_button, ACCENT)
        )

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _hover(button: tk.Button, color: str) -> None:
        if str(button.cget("state")) != "disabled":
            button.configure(bg=color)

    def _set_status(self, message: str, kind: str = "neutral") -> None:
        self._status_kind = kind
        self.status_label.configure(text=message, fg=STATUS_COLORS[kind])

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
            return

        try:
            if not self.file_path.is_file():
                raise FileNotFoundError("not a regular file")
            size = self.file_path.stat().st_size
        except OSError:
            self.file_size = None
            self.file_meta.configure(text="File unavailable", fg=ERROR)
            return

        self.file_size = size
        if size == 0:
            self.file_meta.configure(text="Empty file  ·  0 bytes", fg=ERROR)
        else:
            self.file_meta.configure(
                text=f"{size:,} bytes  ·  last offset {_format_hex(size - 1)}",
                fg=MUTED,
            )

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
        self.backup_check.configure(state=state)
        self.browse_button.configure(
            state=state,
            bg=BROWSE_BG if not busy else BROWSE_ACTIVE,
            cursor="arrow" if busy else "hand2",
        )
        self.random_button.configure(
            state=state,
            text="Corrupting..." if busy else "Randomize values",
            bg=ACCENT if not busy else "#5b3331",
            cursor="arrow" if busy else "hand2",
        )

    def _on_close(self) -> None:
        if self._busy:
            messagebox.showinfo(
                title="Still corrupting",
                message="Cortex is still writing to the file. Hold on a moment.",
                parent=self.root,
            )
            return
        self.root.destroy()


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
