"""CustomTkinter front end."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Callable, List, Optional

import tkinter as tk
from tkinter import filedialog

try:
    import customtkinter as ctk
except ImportError as exc:  # pragma: no cover - dependency check
    raise SystemExit(
        "CustomTkinter is missing. Install the dependencies with:\n"
        "    pip install -r requirements.txt"
    ) from exc

from . import APP_NAME, __version__
from .absclient import AbsClient, AbsError, AuthError, is_plaintext, normalize_url
from .config import Config, resource_path
from .ffmpeg_tools import FfmpegError, download_ffmpeg, find_ffmpeg
from .loudness import TARGET_CHOICES, TARGET_NOTES
from .pipeline import Cancelled, Reporter, clear_cache, run_job
from .planning import Plan, build_plan, format_duration, format_size, sanitize
from .widgets import (
    HAIRLINE,
    MUTED,
    ROW_HOVER,
    Card,
    ChapterTable,
    SelectableList,
    ask_yes_no,
    show_message,
)

PAD = 12
SIDEBAR_WIDTH = 260
WARNING_COLOR = ("#b7791f", "#f0b429")


class App(ctk.CTkFrame):
    def __init__(self, master: ctk.CTk):
        super().__init__(master, fg_color="transparent")
        self.cfg = Config.load()
        ctk.set_appearance_mode(self.cfg.appearance or "System")

        self.master.title(f"{APP_NAME} {__version__}")
        self.master.minsize(940, 660)
        self.master.geometry("1120x740")
        self.grid(row=0, column=0, sticky="nsew")
        master.rowconfigure(0, weight=1)
        master.columnconfigure(0, weight=1)

        self.client: Optional[AbsClient] = None
        self.books: List[dict] = []
        self.item: Optional[dict] = None
        self.item_progress: Optional[dict] = None
        self.plan: Optional[Plan] = None
        self.ffmpeg: Optional[Path] = None

        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.cancel = threading.Event()
        self.worker: Optional[threading.Thread] = None

        self._build_vars()
        self._build_layout()
        self._detect_ffmpeg()
        self._set_window_icon()
        # CustomTkinter sets its own icon shortly after start-up; re-apply ours.
        self.after(300, self._set_window_icon)
        self.after(100, self._drain_events)
        self.master.protocol("WM_DELETE_WINDOW", self._on_close)

        if self.cfg.server_url and (self.cfg.api_key or self.cfg.token):
            self.after(250, lambda: self.on_connect(use_saved_token=True))

    # ------------------------------------------------------------- widgets

    def _build_vars(self) -> None:
        self.var_server = tk.StringVar(value=self.cfg.server_url)
        self.var_user = tk.StringVar(value=self.cfg.username)
        self.var_password = tk.StringVar()
        self.var_apikey = tk.StringVar(value=self.cfg.api_key)
        self.var_authmode = tk.StringVar(value="API key" if self.cfg.api_key else "Password")
        self.var_hours = tk.DoubleVar(value=self.cfg.hours)
        self.var_bitrate = tk.StringVar(value=str(self.cfg.bitrate))
        self.var_mono = tk.BooleanVar(value=self.cfg.mono)
        self.var_normalize = tk.BooleanVar(value=self.cfg.normalize_loudness)
        self.var_loudness = tk.StringVar(value=str(int(self.cfg.loudness_target)))
        self.var_trim = tk.BooleanVar(value=self.cfg.trim_current_chapter)
        self.var_subfolder = tk.BooleanVar(value=self.cfg.book_subfolder)
        self.var_clear = tk.BooleanVar(value=self.cfg.clear_output)
        self.var_output = tk.StringVar(value=self.cfg.output_dir)
        self.var_status = tk.StringVar(value="Not connected.")
        self.var_conn = tk.StringVar(value="Not connected")
        self.var_summary = tk.StringVar(value="")
        self.var_hours_label = tk.StringVar()
        self._update_hours_label()

    def _build_layout(self) -> None:
        self.rowconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self._build_sidebar()
        self._build_main()

    # -- sidebar ----------------------------------------------------------

    def _build_sidebar(self) -> None:
        bar = ctk.CTkFrame(self, width=SIDEBAR_WIDTH, corner_radius=0)
        bar.grid(row=0, column=0, sticky="nsew")
        bar.grid_propagate(False)
        bar.columnconfigure(0, weight=1)
        bar.rowconfigure(7, weight=1)

        ctk.CTkLabel(
            bar,
            text="Audiobookshelf",
            font=ctk.CTkFont(size=19, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=PAD + 6, pady=(PAD + 8, 0))
        ctk.CTkLabel(
            bar,
            text="for Shokz OpenSwim",
            font=ctk.CTkFont(size=12),
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=PAD + 6, pady=(0, PAD + 6))

        ctk.CTkLabel(bar, text="Server", anchor="w", text_color=MUTED).grid(
            row=2, column=0, sticky="ew", padx=PAD + 6
        )
        server = ctk.CTkEntry(bar, textvariable=self.var_server, placeholder_text="abs.example.com")
        server.grid(row=3, column=0, sticky="ew", padx=PAD + 6, pady=(2, PAD))
        server.bind("<Return>", lambda _e: self.on_connect())

        self.mode_switch = ctk.CTkSegmentedButton(
            bar,
            values=["Password", "API key"],
            variable=self.var_authmode,
            command=lambda _v: self._update_auth_mode(),
        )
        self.mode_switch.grid(row=4, column=0, sticky="ew", padx=PAD + 6)

        credentials = ctk.CTkFrame(bar, fg_color="transparent")
        credentials.grid(row=5, column=0, sticky="ew", padx=PAD + 6, pady=(PAD, 0))
        credentials.columnconfigure(0, weight=1)

        self.frame_password = ctk.CTkFrame(credentials, fg_color="transparent")
        self.frame_password.grid(row=0, column=0, sticky="ew")
        self.frame_password.columnconfigure(0, weight=1)
        self._caption(self.frame_password, "User", row=0)
        ctk.CTkEntry(self.frame_password, textvariable=self.var_user).grid(
            row=1, column=0, sticky="ew", pady=(2, 8)
        )
        self._caption(self.frame_password, "Password", row=2)
        password_entry = ctk.CTkEntry(
            self.frame_password, textvariable=self.var_password, show="\u2022"
        )
        password_entry.grid(row=3, column=0, sticky="ew", pady=(2, 0))
        password_entry.bind("<Return>", lambda _e: self.on_connect())

        self.frame_apikey = ctk.CTkFrame(credentials, fg_color="transparent")
        self.frame_apikey.grid(row=0, column=0, sticky="ew")
        self.frame_apikey.columnconfigure(0, weight=1)
        self._caption(self.frame_apikey, "API key", row=0)
        apikey_entry = ctk.CTkEntry(
            self.frame_apikey, textvariable=self.var_apikey, show="\u2022"
        )
        apikey_entry.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        apikey_entry.bind("<Return>", lambda _e: self.on_connect())
        ctk.CTkLabel(
            self.frame_apikey,
            text="Audiobookshelf \u2192 Settings \u2192 Users \u2192 API Keys",
            font=ctk.CTkFont(size=10),
            text_color=MUTED,
            anchor="w",
            wraplength=SIDEBAR_WIDTH - 40,
            justify="left",
        ).grid(row=2, column=0, sticky="ew", pady=(6, 0))
        self._update_auth_mode()

        self.btn_connect = ctk.CTkButton(bar, text="Connect", height=36, command=self.on_connect)
        self.btn_connect.grid(row=6, column=0, sticky="ew", padx=PAD + 6, pady=(PAD, 6))
        self.lbl_conn = ctk.CTkLabel(
            bar,
            textvariable=self.var_conn,
            font=ctk.CTkFont(size=11),
            text_color=MUTED,
            anchor="w",
            wraplength=SIDEBAR_WIDTH - 32,
            justify="left",
        )
        self.lbl_conn.grid(row=7, column=0, sticky="new", padx=PAD + 6)

        ctk.CTkButton(
            bar,
            text="Tools",
            height=32,
            fg_color="transparent",
            border_width=1,
            border_color=HAIRLINE,
            text_color=("gray10", "gray90"),
            hover_color=ROW_HOVER,
            command=self.on_tools_menu,
        ).grid(row=8, column=0, sticky="ew", padx=PAD + 6, pady=(PAD, 6))

        ctk.CTkLabel(bar, text="Appearance", anchor="w", text_color=MUTED).grid(
            row=9, column=0, sticky="ew", padx=PAD + 6
        )
        self.appearance_menu = ctk.CTkOptionMenu(
            bar, values=["System", "Light", "Dark"], command=self.on_appearance
        )
        self.appearance_menu.set(self.cfg.appearance or "System")
        self.appearance_menu.grid(row=10, column=0, sticky="ew", padx=PAD + 6, pady=(2, PAD + 6))

    # -- main area --------------------------------------------------------

    def _build_main(self) -> None:
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew", padx=PAD + 4, pady=PAD + 4)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        # Search bar
        top = ctk.CTkFrame(main, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        # No textvariable here on purpose - that would hide the placeholder.
        self.search_entry = ctk.CTkEntry(
            top, placeholder_text="Search your libraries...", height=34
        )
        self.search_entry.grid(row=0, column=0, sticky="ew")
        self.search_entry.bind("<Return>", lambda _e: self.on_search())
        ctk.CTkButton(top, text="Search", width=90, height=34, command=self.on_search).grid(
            row=0, column=1, padx=(8, 0)
        )
        ctk.CTkButton(
            top,
            text="In progress",
            width=110,
            height=34,
            fg_color="transparent",
            border_width=1,
            border_color=HAIRLINE,
            text_color=("gray10", "gray90"),
            hover_color=ROW_HOVER,
            command=self.on_load_in_progress,
        ).grid(row=0, column=2, padx=(8, 0))

        # Books | chapters
        content = ctk.CTkFrame(main, fg_color="transparent")
        content.grid(row=1, column=0, sticky="nsew", pady=(PAD, 0))
        content.rowconfigure(0, weight=1)
        content.columnconfigure(0, weight=2)
        content.columnconfigure(1, weight=3)

        books_card = Card(content, title="BOOKS")
        books_card.grid(row=0, column=0, sticky="nsew")
        books_card.rowconfigure(books_card.body_row, weight=1)
        books_card.columnconfigure(0, weight=1)
        self.book_list = SelectableList(
            books_card,
            on_select=self.on_select_book,
            placeholder="Connect to see the books you are listening to.",
            fg_color="transparent",
        )
        self.book_list.grid(
            row=books_card.body_row, column=0, sticky="nsew", padx=8, pady=(6, 10)
        )

        plan_card = Card(content, title="CHAPTERS FOR THE PLAYER")
        plan_card.grid(row=0, column=1, sticky="nsew", padx=(PAD, 0))
        plan_card.rowconfigure(plan_card.body_row, weight=1)
        plan_card.columnconfigure(0, weight=1)
        self.chapter_table = ChapterTable(
            plan_card, placeholder="Select a book to see the plan.", fg_color="transparent"
        )
        self.chapter_table.grid(
            row=plan_card.body_row, column=0, sticky="nsew", padx=8, pady=(6, 4)
        )
        self.lbl_summary = ctk.CTkLabel(
            plan_card,
            textvariable=self.var_summary,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=MUTED,
        )
        self.lbl_summary.grid(
            row=plan_card.body_row + 1, column=0, sticky="ew", padx=14, pady=(0, 10)
        )

        self._build_options(main)
        self._build_actions(main)

    def _build_options(self, main) -> None:
        card = Card(main, title="OPTIONS")
        card.grid(row=2, column=0, sticky="ew", pady=(PAD, 0))
        card.columnconfigure(1, weight=1)
        row = card.body_row

        ctk.CTkLabel(card, text="Playback time", anchor="w").grid(
            row=row, column=0, sticky="w", padx=(14, 10), pady=(10, 0)
        )
        slider = ctk.CTkSlider(
            card,
            from_=0.5,
            to=8.0,
            number_of_steps=30,
            variable=self.var_hours,
            command=lambda _v: self._on_hours_changed(),
        )
        slider.grid(row=row, column=1, sticky="ew", pady=(10, 0))
        ctk.CTkLabel(
            card, textvariable=self.var_hours_label, width=54, anchor="e"
        ).grid(row=row, column=2, sticky="e", padx=(10, 14), pady=(10, 0))

        ctk.CTkLabel(card, text="Quality", anchor="w").grid(
            row=row + 1, column=0, sticky="w", padx=(14, 10), pady=(10, 0)
        )
        quality = ctk.CTkFrame(card, fg_color="transparent")
        quality.grid(row=row + 1, column=1, columnspan=2, sticky="ew", pady=(10, 0), padx=(0, 14))
        ctk.CTkOptionMenu(
            quality, values=["32", "48", "64", "96", "128"], variable=self.var_bitrate, width=90
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(quality, text="kbit/s", text_color=MUTED).grid(
            row=0, column=1, padx=(8, 20), sticky="w"
        )
        ctk.CTkSwitch(quality, text="Mono", variable=self.var_mono).grid(row=0, column=2, sticky="w")

        ctk.CTkLabel(card, text="Loudness", anchor="w").grid(
            row=row + 2, column=0, sticky="w", padx=(14, 10), pady=(10, 0)
        )
        loud = ctk.CTkFrame(card, fg_color="transparent")
        loud.grid(row=row + 2, column=1, columnspan=2, sticky="ew", pady=(10, 0), padx=(0, 14))
        self.menu_loudness = ctk.CTkOptionMenu(
            loud,
            values=list(TARGET_CHOICES),
            variable=self.var_loudness,
            width=90,
            command=lambda _v: self._update_loudness_note(),
        )
        self.menu_loudness.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(loud, text="LUFS", text_color=MUTED).grid(
            row=0, column=1, padx=(8, 20), sticky="w"
        )
        ctk.CTkSwitch(
            loud,
            text="Match every book",
            variable=self.var_normalize,
            command=self._update_loudness_note,
        ).grid(row=0, column=2, sticky="w")
        self.lbl_loudness = ctk.CTkLabel(
            card, text="", anchor="w", font=ctk.CTkFont(size=11), text_color=MUTED
        )
        self.lbl_loudness.grid(
            row=row + 3, column=1, columnspan=2, sticky="w", pady=(2, 0), padx=(0, 14)
        )
        self._update_loudness_note()

        switches = ctk.CTkFrame(card, fg_color="transparent")
        switches.grid(
            row=row + 4, column=0, columnspan=3, sticky="ew", padx=14, pady=(14, 12)
        )
        for column in range(3):
            switches.columnconfigure(column, weight=1)
        ctk.CTkSwitch(
            switches,
            text="Start at current position",
            variable=self.var_trim,
            command=self.refresh_plan,
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkSwitch(switches, text="Sub-folder per book", variable=self.var_subfolder).grid(
            row=0, column=1, sticky="w"
        )
        ctk.CTkSwitch(switches, text="Delete old mp3s first", variable=self.var_clear).grid(
            row=0, column=2, sticky="w"
        )

        output = ctk.CTkFrame(card, fg_color="transparent")
        output.grid(row=row + 5, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 14))
        output.columnconfigure(1, weight=1)
        ctk.CTkLabel(output, text="Save to", anchor="w", width=96).grid(row=0, column=0, sticky="w")
        ctk.CTkEntry(
            output, textvariable=self.var_output, placeholder_text="e.g. E:\\ (the Shokz drive)"
        ).grid(row=0, column=1, sticky="ew")
        ctk.CTkButton(
            output,
            text="Browse",
            width=90,
            fg_color="transparent",
            border_width=1,
            border_color=HAIRLINE,
            text_color=("gray10", "gray90"),
            hover_color=ROW_HOVER,
            command=self.on_browse,
        ).grid(row=0, column=2, padx=(8, 0))

    def _build_actions(self, main) -> None:
        actions = ctk.CTkFrame(main, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew", pady=(PAD, 0))
        actions.columnconfigure(2, weight=1)

        self.btn_go = ctk.CTkButton(
            actions,
            text="Download & convert",
            height=40,
            width=190,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self.on_download,
            state="disabled",
        )
        self.btn_go.grid(row=0, column=0)
        self.btn_cancel = ctk.CTkButton(
            actions,
            text="Cancel",
            height=40,
            width=90,
            fg_color="transparent",
            border_width=1,
            border_color=HAIRLINE,
            text_color=("gray10", "gray90"),
            hover_color=ROW_HOVER,
            command=self.on_cancel,
            state="disabled",
        )
        self.btn_cancel.grid(row=0, column=1, padx=(8, 0))
        self.progress = ctk.CTkProgressBar(actions, height=10)
        self.progress.set(0)
        self.progress.grid(row=0, column=2, sticky="ew", padx=(PAD, 0))

        self.lbl_status = ctk.CTkLabel(
            main, textvariable=self.var_status, anchor="w", text_color=MUTED
        )
        self.lbl_status.grid(row=4, column=0, sticky="ew", pady=(10, 0))

        self.log_widget = ctk.CTkTextbox(main, height=110, activate_scrollbars=True)
        self.log_widget.grid(row=5, column=0, sticky="ew", pady=(4, 0))
        self.log_widget.configure(state="disabled")

    # ------------------------------------------------------- worker plumbing

    def _post(self, kind: str, payload=None) -> None:
        self.events.put((kind, payload))

    def _drain_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                handler = getattr(self, f"_ev_{kind}", None)
                if handler:
                    handler(payload)
        except queue.Empty:
            pass
        self.after(100, self._drain_events)

    def _ev_log(self, text: str) -> None:
        self.log_widget.configure(state="normal")
        self.log_widget.insert("end", text + "\n")
        self.log_widget.see("end")
        self.log_widget.configure(state="disabled")

    def _ev_status(self, text: str) -> None:
        self.var_status.set(text)

    def _ev_progress(self, value: float) -> None:
        self.progress.set(max(0.0, min(1.0, value)))

    def _ev_error(self, text: str) -> None:
        self._ev_status(text.splitlines()[0] if text else "Error")
        self._ev_log("ERROR: " + text)
        show_message(self.master, APP_NAME, text)

    def _ev_busy(self, busy: bool) -> None:
        self.btn_connect.configure(state="disabled" if busy else "normal")
        self.btn_cancel.configure(state="normal" if busy else "disabled")
        self.btn_go.configure(
            state="disabled" if busy or not (self.plan and self.plan.chapters) else "normal"
        )

    def _ev_connected(self, payload: tuple) -> None:
        name, plaintext = payload
        self.var_conn.set(
            f"Connected as {name}\n{self.cfg.server_url}"
            + ("\n\u26a0 unencrypted HTTP" if plaintext else "")
        )
        self.lbl_conn.configure(text_color=WARNING_COLOR if plaintext else MUTED)

    def _ev_books(self, books: List[dict]) -> None:
        self.books = books
        self.book_list.set_items(
            [_book_label(b) for b in books],
            placeholder="No books found." if self.client else "Connect to see your books.",
        )

    def _ev_ffmpeg(self, _payload=None) -> None:
        self._detect_ffmpeg()

    def _ev_plan(self, plan: Optional[Plan]) -> None:
        self.plan = plan
        if plan is None or not plan.chapters:
            self.chapter_table.set_rows(
                [],
                placeholder=(
                    "No chapters could be determined for this book."
                    if plan
                    else "Select a book to see the plan."
                ),
            )
            self.var_summary.set("")
            self.btn_go.configure(state="disabled")
            return
        self.chapter_table.set_rows(
            [
                (str(c.number), c.chapter.title, format_duration(c.duration))
                for c in plan.chapters
            ]
        )
        first = plan.chapters[0].chapter
        self.var_summary.set(
            "{n} chapters  \u00b7  {dur} playback  \u00b7  {size} to download\n"
            "Starting at chapter {idx}/{total} \u201c{title}\u201d  \u00b7  "
            "your progress: {pos}".format(
                n=len(plan.chapters),
                dur=format_duration(plan.duration),
                size=format_size(plan.download_bytes),
                idx=plan.start_chapter_index + 1,
                total=plan.total_chapters,
                title=first.title,
                pos=format_duration(plan.current_time),
            )
        )
        self.btn_go.configure(state="normal" if self.worker is None else "disabled")

    def _ev_done(self, folder: Optional[str]) -> None:
        self.worker = None
        self._ev_busy(False)
        if folder:
            self._ev_log(f"Finished: {folder}")

    def _run_async(self, func: Callable[[], None]) -> None:
        if self.worker is not None and self.worker.is_alive():
            show_message(self.master, APP_NAME, "Please wait for the running task to finish.")
            return
        self.cancel.clear()
        self._ev_busy(True)

        def wrapper() -> None:
            try:
                func()
            except Cancelled:
                self._post("status", "Cancelled.")
                self._post("log", "Cancelled.")
            except (AbsError, FfmpegError, ValueError, OSError) as exc:
                self._post("error", str(exc))
            except Exception:  # noqa: BLE001 - keep the GUI alive
                self._post("error", traceback.format_exc(limit=3))
            finally:
                self._post("done", None)

        self.worker = threading.Thread(target=wrapper, daemon=True)
        self.worker.start()

    # -------------------------------------------------------------- actions

    def on_connect(self, use_saved_token: bool = False) -> None:
        raw_server = self.var_server.get().strip()
        if not raw_server:
            show_message(self.master, APP_NAME, "Please enter the server address.")
            return
        try:
            server = normalize_url(raw_server)
        except AbsError as exc:
            show_message(self.master, APP_NAME, str(exc))
            return
        # Show what we will actually talk to (a bare host becomes https://).
        self.var_server.set(server)

        api_mode = self.var_authmode.get() == "API key"
        api_key = self.var_apikey.get().strip() if api_mode else ""
        username = self.var_user.get().strip()
        password = "" if api_mode else self.var_password.get()

        if not self._confirm_plaintext(server, sending_secret=bool(password or api_key)):
            return

        saved_token = "" if password else self.cfg.token
        saved_refresh = "" if password else self.cfg.refresh_token
        if api_mode and not api_key:
            api_key = self.cfg.api_key
        ca_bundle = self.cfg.ca_bundle

        def job() -> None:
            client = AbsClient(
                server,
                token=saved_token,
                refresh_token=saved_refresh,
                api_key=api_key,
                ca_bundle=ca_bundle,
                on_tokens=self._store_tokens,
            )
            if password:
                self._post("status", "Signing in...")
                client.login(username, password)
            elif not client.has_credentials:
                raise AuthError(
                    "Enter your password, or paste an API key from "
                    "Audiobookshelf (Settings > Users > API Keys)."
                )
            user = client.me()
            self.client = client
            self.cfg.server_url = client.base_url
            self.cfg.username = username or (user.get("username") or "")
            self.cfg.api_key = client.api_key
            self.cfg.token = client.token
            self.cfg.refresh_token = client.refresh_token
            self.cfg.save()
            name = user.get("username") or username
            self._post("connected", (name, client.uses_plaintext))
            self._post("log", f"Connected to {client.base_url}")
            self._post("books", client.items_in_progress())
            self._post("status", "Select the book you are listening to.")

        self._run_async(job)

    def _confirm_plaintext(self, server: str, sending_secret: bool) -> bool:
        """Never send credentials over plain HTTP without an explicit yes."""
        if not is_plaintext(server) or not sending_secret:
            return True
        if self.cfg.allow_plaintext_http:
            return True
        proceed = ask_yes_no(
            self.master,
            "Unencrypted connection",
            f"{server} is an unencrypted connection.\n\n"
            "Your password or API key would be sent over the network in plain "
            "text, where anyone on the same network can read it.\n\n"
            "Use https:// instead if your server supports it.\n\n"
            "Continue anyway?",
            danger=True,
        )
        if proceed:
            self.cfg.allow_plaintext_http = True
            self.cfg.save()
        return proceed

    def _store_tokens(self, token: str, refresh_token: str) -> None:
        """Persist rotated tokens (called from the worker thread)."""
        self.cfg.token = token
        self.cfg.refresh_token = refresh_token
        self.cfg.save()

    def on_sign_out(self) -> None:
        if not ask_yes_no(
            self.master,
            "Sign out",
            "Forget the saved API key and tokens on this computer?",
            danger=True,
        ):
            return
        self.cfg.forget_credentials()
        self.cfg.save()
        self.client = None
        self.var_apikey.set("")
        self.var_password.set("")
        self.var_conn.set("Not connected")
        self.lbl_conn.configure(text_color=MUTED)
        self._ev_books([])
        self._ev_plan(None)
        self._ev_status("Signed out.")

    def on_set_ca_bundle(self) -> None:
        path = filedialog.askopenfilename(
            title="Select the CA certificate of your server",
            filetypes=[("Certificates", "*.pem *.crt *.cer"), ("All files", "*.*")],
        )
        if not path:
            return
        self.cfg.ca_bundle = path
        self.cfg.save()
        self._ev_log(f"Server certificate: {path}")
        self._ev_status("Certificate set - press Connect again.")

    def on_load_in_progress(self) -> None:
        if not self._require_client():
            return
        client = self.client

        def job() -> None:
            self._post("status", "Loading books in progress...")
            self._post("books", client.items_in_progress())
            self._post("status", "Select the book you are listening to.")

        self._run_async(job)

    def on_search(self) -> None:
        query = self.search_entry.get().strip()
        if not query:
            self.on_load_in_progress()
            return
        if not self._require_client():
            return
        client = self.client

        def job() -> None:
            self._post("status", f"Searching for '{query}'...")
            self._post("books", client.search_books(query))
            self._post("status", "Search finished.")

        self._run_async(job)

    def on_select_book(self, index: int) -> None:
        if not self.client or not (0 <= index < len(self.books)):
            return
        item_id = self.books[index].get("id")
        if not item_id:
            return
        client = self.client

        def job() -> None:
            self._post("status", "Loading chapters and progress...")
            item = client.item(item_id)
            progress = client.progress(item_id)
            self.item = item
            self.item_progress = progress
            self.cfg.last_item_id = item_id
            plan = build_plan(item, progress, self._target_seconds(), self.var_trim.get())
            self._post("plan", plan)
            self._post("status", "Ready.")

        self._run_async(job)

    def refresh_plan(self) -> None:
        if not self.item:
            return
        plan = build_plan(
            self.item, self.item_progress, self._target_seconds(), self.var_trim.get()
        )
        self._ev_plan(plan)

    def on_download(self) -> None:
        if not self.plan or not self.plan.chapters or not self.client:
            show_message(self.master, APP_NAME, "Select a book first.")
            return
        if not self._require_ffmpeg():
            return
        output = Path(self.var_output.get().strip() or ".")
        if self.var_clear.get():
            target = output / sanitize(self.plan.title, 50) if self.var_subfolder.get() else output
            if not ask_yes_no(
                self.master,
                "Delete old files",
                f"Delete all existing .mp3 files in\n{target}\nbefore writing the new ones?",
                danger=True,
            ):
                return
        self._save_options()

        client, plan, ffmpeg = self.client, self.plan, self.ffmpeg
        bitrate, mono = int(self.var_bitrate.get()), self.var_mono.get()
        subfolder, clear = self.var_subfolder.get(), self.var_clear.get()
        normalize, loud_target = self.var_normalize.get(), self._loudness_target()

        def job() -> None:
            reporter = Reporter(
                log=lambda text: self._post("log", text),
                progress=lambda value: self._post("progress", value),
                status=lambda text: self._post("status", text),
                cancel=self.cancel,
            )
            folder = run_job(
                client,
                plan,
                output,
                ffmpeg,
                reporter,
                bitrate=bitrate,
                mono=mono,
                book_subfolder=subfolder,
                clear_output=clear,
                normalize_loudness=normalize,
                loudness_target=loud_target,
            )
            self._post("done", str(folder))

        self._run_async(job)

    def on_cancel(self) -> None:
        self.cancel.set()
        self._ev_status("Cancelling...")

    def on_browse(self) -> None:
        folder = filedialog.askdirectory(
            title="Select the output folder (e.g. the Shokz drive)",
            initialdir=self.var_output.get() or str(Path.home()),
        )
        if folder:
            self.var_output.set(folder)
            self._save_options()

    def on_open_output(self) -> None:
        folder = Path(self.var_output.get().strip() or ".")
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(folder))  # noqa: S606 - intended
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError as exc:
            show_message(self.master, APP_NAME, str(exc))

    def on_clear_cache(self) -> None:
        if not ask_yes_no(
            self.master,
            "Clear cache",
            "Delete all cached source files?\nThey will be re-downloaded when needed.",
            danger=True,
        ):
            return
        freed = clear_cache()
        self._ev_log(f"Cache cleared ({format_size(freed)} freed).")

    def on_locate_ffmpeg(self) -> None:
        path = filedialog.askopenfilename(
            title="Select ffmpeg executable",
            filetypes=[("ffmpeg", "ffmpeg.exe ffmpeg"), ("All files", "*.*")],
        )
        if path:
            self.cfg.ffmpeg_path = path
            self.cfg.save()
            self._detect_ffmpeg()

    def on_download_ffmpeg(self) -> None:
        def job() -> None:
            self._post("status", "Fetching the publisher's checksum...")

            def on_progress(done: int, total: int) -> None:
                self._post("progress", done / total if total else 0.0)
                self._post("status", "Downloading ffmpeg...")

            path = download_ffmpeg(
                on_progress, self.cancel, on_log=lambda text: self._post("log", text)
            )
            self.cfg.ffmpeg_path = str(path)
            self.cfg.save()
            self._post("log", f"ffmpeg installed: {path}")
            self._post("status", "ffmpeg is ready.")
            self._post("progress", 0.0)
            self._post("ffmpeg", None)

        self._run_async(job)

    def on_appearance(self, mode: str) -> None:
        ctk.set_appearance_mode(mode)
        self.cfg.appearance = mode
        self.cfg.save()

    def on_tools_menu(self) -> None:
        """Pop up the tools menu, coloured to match the current theme."""
        dark = ctk.get_appearance_mode() == "Dark"
        menu = tk.Menu(
            self.master,
            tearoff=0,
            bg="#2b2b2b" if dark else "#fafafa",
            fg="#dce4ee" if dark else "#1a1a1a",
            activebackground="#1f6aa5",
            activeforeground="#ffffff",
            bd=0,
            relief="flat",
        )
        menu.add_command(label="Sign out (forget saved credentials)", command=self.on_sign_out)
        menu.add_command(label="Server certificate...", command=self.on_set_ca_bundle)
        menu.add_separator()
        menu.add_command(label="Locate ffmpeg...", command=self.on_locate_ffmpeg)
        menu.add_command(label="Download ffmpeg (Windows)", command=self.on_download_ffmpeg)
        menu.add_separator()
        menu.add_command(label="Open output folder", command=self.on_open_output)
        menu.add_command(label="Clear download cache", command=self.on_clear_cache)
        menu.add_separator()
        menu.add_command(label="About", command=self.on_about)
        try:
            widget = self.focus_get() or self.master
            menu.tk_popup(widget.winfo_pointerx(), widget.winfo_pointery())
        finally:
            menu.grab_release()

    def on_about(self) -> None:
        show_message(
            self.master,
            f"About {APP_NAME}",
            f"{APP_NAME} {__version__}\n\n"
            "Downloads the chapters you are about to listen to from Audiobookshelf\n"
            "and converts them into one mp3 per chapter for the Shokz OpenSwim.\n\n"
            f"ffmpeg: {self.ffmpeg or 'not found'}",
        )

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _caption(parent, text: str, row: int) -> None:
        """Small label above an entry. CustomTkinter hides placeholder_text
        as soon as a textvariable is bound, so fields get real captions."""
        ctk.CTkLabel(
            parent, text=text, anchor="w", font=ctk.CTkFont(size=11), text_color=MUTED
        ).grid(row=row, column=0, sticky="ew")

    def _loudness_target(self) -> float:
        try:
            return float(self.var_loudness.get())
        except (ValueError, tk.TclError):
            return -16.0

    def _update_loudness_note(self) -> None:
        if not self.var_normalize.get():
            self.lbl_loudness.configure(
                text="Off - each book keeps the level its publisher mastered it at."
            )
            self.menu_loudness.configure(state="disabled")
            return
        self.menu_loudness.configure(state="normal")
        note = TARGET_NOTES.get(self.var_loudness.get(), "")
        self.lbl_loudness.configure(
            text=f"{note}. One gain per book, so chapters keep their relative levels."
        )

    def _set_window_icon(self) -> None:
        """Title-bar icon. Never let a missing asset stop the app starting."""
        try:
            ico = resource_path("assets", "icon.ico")
            if os.name == "nt" and ico.is_file():
                self.master.iconbitmap(default=str(ico))
                return
            png = resource_path("assets", "icon-64.png")
            if png.is_file():
                self._icon_image = tk.PhotoImage(file=str(png))
                self.master.iconphoto(True, self._icon_image)
        except Exception:  # noqa: BLE001 - cosmetic only
            pass

    def _update_auth_mode(self) -> None:
        """Show either the user+password fields or the API-key field."""
        if self.var_authmode.get() == "API key":
            self.frame_password.grid_remove()
            self.frame_apikey.grid()
        else:
            self.frame_apikey.grid_remove()
            self.frame_password.grid()

    def _on_hours_changed(self) -> None:
        self._update_hours_label()
        self.refresh_plan()

    def _update_hours_label(self) -> None:
        hours = self.var_hours.get()
        whole = int(hours)
        minutes = int(round((hours - whole) * 60))
        self.var_hours_label.set(f"{whole}:{minutes:02d} h")

    def _target_seconds(self) -> float:
        try:
            hours = float(self.var_hours.get())
        except (ValueError, tk.TclError):
            hours = 2.0
            self.var_hours.set(hours)
        return max(0.25, hours) * 3600.0

    def _require_client(self) -> bool:
        if self.client is None:
            show_message(self.master, APP_NAME, "Connect to your Audiobookshelf server first.")
            return False
        return True

    def _require_ffmpeg(self) -> bool:
        if self.ffmpeg:
            return True
        self._detect_ffmpeg()
        if self.ffmpeg:
            return True
        show_message(
            self.master,
            APP_NAME,
            "ffmpeg was not found.\n\n"
            "Use Tools > Download ffmpeg (Windows) to install it automatically, "
            "or Tools > Locate ffmpeg... if you already have it.",
        )
        return False

    def _detect_ffmpeg(self) -> None:
        found = find_ffmpeg(self.cfg.ffmpeg_path)
        self.ffmpeg = found[0] if found else None
        if self.ffmpeg is None:
            self._ev_status("ffmpeg not found - see the Tools menu.")

    def _save_options(self) -> None:
        self.cfg.output_dir = self.var_output.get().strip()
        self.cfg.hours = float(self._target_seconds() / 3600.0)
        self.cfg.bitrate = int(self.var_bitrate.get())
        self.cfg.mono = self.var_mono.get()
        self.cfg.normalize_loudness = self.var_normalize.get()
        self.cfg.loudness_target = self._loudness_target()
        self.cfg.trim_current_chapter = self.var_trim.get()
        self.cfg.book_subfolder = self.var_subfolder.get()
        self.cfg.clear_output = self.var_clear.get()
        self.cfg.server_url = self.var_server.get().strip()
        self.cfg.username = self.var_user.get().strip()
        self.cfg.save()

    def _on_close(self) -> None:
        self.cancel.set()
        self._save_options()
        self.master.destroy()


def _book_label(book: dict) -> str:
    media = book.get("media") or {}
    metadata = media.get("metadata") or {}
    title = metadata.get("title") or book.get("id") or "Unknown"
    author = metadata.get("authorName") or metadata.get("author") or ""
    progress = book.get("userMediaProgress") or {}
    percent = progress.get("progress")
    suffix = f"   {percent * 100:.0f}%" if isinstance(percent, (int, float)) else ""
    return f"{title}{'  -  ' + author if author else ''}{suffix}"


def main() -> int:
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    App(root)
    root.mainloop()
    return 0
