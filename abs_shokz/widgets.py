"""Reusable CustomTkinter widgets.

CustomTkinter has no list or table widget and no message boxes, so the few we
need are built here from scrollable frames and a modal window - that keeps the
whole app in one visual language instead of mixing in native Tk dialogs.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence

import customtkinter as ctk

# Colour pairs are (light, dark) - CustomTkinter picks the right one.
MUTED = ("gray45", "gray60")
HAIRLINE = ("gray82", "gray28")
DANGER = ("#c0392b", "#e74c3c")
DANGER_HOVER = ("#a93226", "#c0392b")
ROW_SELECTED = ("#3a7ebf", "#1f6aa5")
ROW_HOVER = ("gray86", "gray25")


class SelectableList(ctk.CTkScrollableFrame):
    """A scrollable list of rows the user can click, with one selection."""

    def __init__(
        self,
        master,
        on_select: Optional[Callable[[int], None]] = None,
        placeholder: str = "",
        **kwargs,
    ):
        super().__init__(master, **kwargs)
        self.grid_columnconfigure(0, weight=1)
        self._on_select = on_select
        self._placeholder_text = placeholder
        self._rows: List[ctk.CTkButton] = []
        self._selected: Optional[int] = None
        self._placeholder = ctk.CTkLabel(self, text=placeholder, text_color=MUTED)
        self._show_placeholder()

    def _show_placeholder(self) -> None:
        if self._placeholder_text:
            self._placeholder.configure(text=self._placeholder_text)
            self._placeholder.grid(row=0, column=0, pady=16, padx=8)

    def set_items(self, labels: Sequence[str], placeholder: Optional[str] = None) -> None:
        for row in self._rows:
            row.destroy()
        self._rows.clear()
        self._selected = None
        self._placeholder.grid_forget()
        if placeholder is not None:
            self._placeholder_text = placeholder
        if not labels:
            self._show_placeholder()
            return
        for index, label in enumerate(labels):
            button = ctk.CTkButton(
                self,
                text=label,
                anchor="w",
                height=32,
                corner_radius=6,
                fg_color="transparent",
                hover_color=ROW_HOVER,
                text_color=("gray10", "gray90"),
                command=lambda i=index: self._clicked(i),
            )
            button.grid(row=index, column=0, sticky="ew", pady=1)
            self._rows.append(button)

    def _clicked(self, index: int) -> None:
        self.select(index)
        if self._on_select:
            self._on_select(index)

    def select(self, index: Optional[int]) -> None:
        for position, row in enumerate(self._rows):
            selected = position == index
            row.configure(
                fg_color=ROW_SELECTED if selected else "transparent",
                text_color=("white", "white") if selected else ("gray10", "gray90"),
            )
        self._selected = index

    @property
    def selection(self) -> Optional[int]:
        return self._selected


class ChapterTable(ctk.CTkScrollableFrame):
    """Read-only three-column table: number, chapter title, length."""

    def __init__(self, master, placeholder: str = "", **kwargs):
        super().__init__(master, **kwargs)
        self.grid_columnconfigure(1, weight=1)
        self._placeholder_text = placeholder
        self._cells: List[ctk.CTkLabel] = []
        self._placeholder = ctk.CTkLabel(self, text=placeholder, text_color=MUTED)
        self._placeholder.grid(row=0, column=0, columnspan=3, pady=16, padx=8)

    def set_rows(self, rows: Sequence[Sequence[str]], placeholder: Optional[str] = None) -> None:
        for cell in self._cells:
            cell.destroy()
        self._cells.clear()
        self._placeholder.grid_forget()
        if placeholder is not None:
            self._placeholder_text = placeholder
        if not rows:
            self._placeholder.configure(text=self._placeholder_text)
            self._placeholder.grid(row=0, column=0, columnspan=3, pady=16, padx=8)
            return
        for index, (number, title, length) in enumerate(rows):
            values = (
                (number, "e", MUTED, 34),
                (title, "w", ("gray10", "gray90"), None),
                (length, "e", MUTED, 60),
            )
            for column, (text, anchor, color, width) in enumerate(values):
                label = ctk.CTkLabel(
                    self,
                    text=text,
                    anchor=anchor,
                    text_color=color,
                    width=width or 0,
                )
                label.grid(row=index, column=column, sticky="ew", padx=(8, 8), pady=3)
                self._cells.append(label)


class Card(ctk.CTkFrame):
    """A titled panel."""

    def __init__(self, master, title: str = "", **kwargs):
        kwargs.setdefault("corner_radius", 10)
        super().__init__(master, **kwargs)
        self._row = 0
        if title:
            self.title_label = ctk.CTkLabel(
                self,
                text=title,
                anchor="w",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=MUTED,
            )
            self.title_label.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 0))
            self._row = 1

    @property
    def body_row(self) -> int:
        return self._row


class Dialog(ctk.CTkToplevel):
    """Modal message / confirmation window styled like the rest of the app."""

    def __init__(
        self,
        parent,
        title: str,
        message: str,
        ok_text: str = "OK",
        cancel_text: Optional[str] = None,
        danger: bool = False,
    ):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.result = False
        self.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self,
            text=message,
            justify="left",
            wraplength=420,
        ).grid(row=0, column=0, padx=24, pady=(24, 16), sticky="w")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=1, column=0, padx=24, pady=(0, 20), sticky="e")

        if cancel_text:
            ctk.CTkButton(
                buttons,
                text=cancel_text,
                width=96,
                fg_color="transparent",
                border_width=1,
                border_color=HAIRLINE,
                text_color=("gray10", "gray90"),
                hover_color=ROW_HOVER,
                command=self._cancel,
            ).grid(row=0, column=0, padx=(0, 8))

        ok = ctk.CTkButton(buttons, text=ok_text, width=96, command=self._ok)
        if danger:
            ok.configure(fg_color=DANGER, hover_color=DANGER_HOVER)
        ok.grid(row=0, column=1)

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        self.update_idletasks()
        self._centre_on(parent)
        # transient+grab must come after the window is drawn or it can flicker.
        self.transient(parent)
        self.grab_set()
        ok.focus_set()

    def _centre_on(self, parent) -> None:
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 3
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:  # noqa: BLE001 - positioning is cosmetic
            pass

    def _ok(self) -> None:
        self.result = True
        self.destroy()

    def _cancel(self) -> None:
        self.result = False
        self.destroy()

    @classmethod
    def show(cls, parent, title: str, message: str, **kwargs) -> bool:
        dialog = cls(parent, title, message, **kwargs)
        parent.wait_window(dialog)
        return dialog.result


def show_message(parent, title: str, message: str) -> None:
    Dialog.show(parent, title, message)


def ask_yes_no(parent, title: str, message: str, danger: bool = False) -> bool:
    return Dialog.show(
        parent,
        title,
        message,
        ok_text="Yes",
        cancel_text="Cancel",
        danger=danger,
    )
