"""Minimal Tkinter front end."""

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
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, __version__
from .absclient import AbsClient, AbsError, AuthError, is_plaintext, normalize_url
from .config import Config
from .ffmpeg_tools import FfmpegError, download_ffmpeg, find_ffmpeg
from .pipeline import Cancelled, Reporter, clear_cache, run_job
from .planning import Plan, build_plan, format_duration, format_size, sanitize

PAD = 6


class App(ttk.Frame):
    def __init__(self, master: tk.Tk):
        super().__init__(master, padding=PAD)
        self.master.title(f"{APP_NAME} {__version__}")
        self.master.minsize(820, 600)
        self.master.geometry("940x680")
        self.grid(row=0, column=0, sticky="nsew")
        master.rowconfigure(0, weight=1)
        master.columnconfigure(0, weight=1)

        self.cfg = Config.load()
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
        self._build_menu()
        self._build_widgets()
        self._detect_ffmpeg()
        self.after(100, self._drain_events)
        self.master.protocol("WM_DELETE_WINDOW", self._on_close)

        if self.cfg.server_url and (self.cfg.api_key or self.cfg.token):
            self.after(200, lambda: self.on_connect(use_saved_token=True))

    # ------------------------------------------------------------- widgets

    def _build_vars(self) -> None:
        self.var_server = tk.StringVar(value=self.cfg.server_url)
        self.var_user = tk.StringVar(value=self.cfg.username)
        self.var_password = tk.StringVar()
        self.var_apikey = tk.StringVar(value=self.cfg.api_key)
        self.var_authmode = tk.StringVar(value="API key" if self.cfg.api_key else "Password")
        self.var_search = tk.StringVar()
        self.var_hours = tk.StringVar(value=str(self.cfg.hours))
        self.var_bitrate = tk.StringVar(value=str(self.cfg.bitrate))
        self.var_mono = tk.BooleanVar(value=self.cfg.mono)
        self.var_trim = tk.BooleanVar(value=self.cfg.trim_current_chapter)
        self.var_subfolder = tk.BooleanVar(value=self.cfg.book_subfolder)
        self.var_clear = tk.BooleanVar(value=self.cfg.clear_output)
        self.var_output = tk.StringVar(value=self.cfg.output_dir)
        self.var_status = tk.StringVar(value="Not connected.")
        self.var_summary = tk.StringVar(value="No book selected.")
        self.var_progress = tk.DoubleVar(value=0.0)

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.master)
        tools = tk.Menu(menubar, tearoff=0)
        tools.add_command(label="Sign out (forget saved credentials)", command=self.on_sign_out)
        tools.add_command(label="Server certificate...", command=self.on_set_ca_bundle)
        tools.add_separator()
        tools.add_command(label="Locate ffmpeg...", command=self.on_locate_ffmpeg)
        tools.add_command(label="Download ffmpeg (Windows)", command=self.on_download_ffmpeg)
        tools.add_separator()
        tools.add_command(label="Open output folder", command=self.on_open_output)
        tools.add_command(label="Clear download cache", command=self.on_clear_cache)
        menubar.add_cascade(label="Tools", menu=tools)
        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="About", command=self.on_about)
        menubar.add_cascade(label="Help", menu=help_menu)
        self.master.config(menu=menubar)

    def _build_widgets(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        # --- connection row -------------------------------------------------
        conn = ttk.LabelFrame(self, text="Audiobookshelf server", padding=PAD)
        conn.grid(row=0, column=0, sticky="ew")
        # Let the credential fields take the slack, not the mode selector.
        conn.columnconfigure(3, weight=1)

        ttk.Label(conn, text="Server").grid(row=0, column=0, padx=(0, 4), sticky="w")
        server_entry = ttk.Entry(conn, textvariable=self.var_server)
        server_entry.grid(row=0, column=1, columnspan=3, sticky="ew")
        server_entry.bind("<Return>", lambda _e: self.on_connect())
        self.btn_connect = ttk.Button(conn, text="Connect", command=self.on_connect)
        self.btn_connect.grid(row=0, column=4, rowspan=2, padx=(PAD, 0), sticky="ns")

        ttk.Label(conn, text="Sign in with").grid(row=1, column=0, padx=(0, 4), pady=(4, 0), sticky="w")
        mode = ttk.Combobox(
            conn,
            textvariable=self.var_authmode,
            values=("Password", "API key"),
            width=10,
            state="readonly",
        )
        mode.grid(row=1, column=1, pady=(4, 0), sticky="w")
        mode.bind("<<ComboboxSelected>>", lambda _e: self._update_auth_mode())

        # Password mode: user + password. API-key mode: a single key field.
        self.frame_password = ttk.Frame(conn)
        self.frame_password.grid(row=1, column=2, columnspan=2, pady=(4, 0), sticky="ew")
        ttk.Label(self.frame_password, text="User").grid(row=0, column=0, padx=(PAD, 4))
        ttk.Entry(self.frame_password, textvariable=self.var_user, width=16).grid(row=0, column=1)
        ttk.Label(self.frame_password, text="Password").grid(row=0, column=2, padx=(PAD, 4))
        password_entry = ttk.Entry(
            self.frame_password, textvariable=self.var_password, show="*", width=18
        )
        password_entry.grid(row=0, column=3)
        password_entry.bind("<Return>", lambda _e: self.on_connect())

        self.frame_apikey = ttk.Frame(conn)
        self.frame_apikey.grid(row=1, column=2, columnspan=2, pady=(4, 0), sticky="ew")
        self.frame_apikey.columnconfigure(1, weight=1)
        ttk.Label(self.frame_apikey, text="API key").grid(row=0, column=0, padx=(PAD, 4))
        apikey_entry = ttk.Entry(self.frame_apikey, textvariable=self.var_apikey, show="*")
        apikey_entry.grid(row=0, column=1, sticky="ew")
        apikey_entry.bind("<Return>", lambda _e: self.on_connect())
        self._update_auth_mode()

        # --- middle: books | plan -------------------------------------------
        middle = ttk.Frame(self)
        middle.grid(row=1, column=0, sticky="nsew", pady=(PAD, 0))
        middle.rowconfigure(0, weight=1)
        middle.columnconfigure(0, weight=2)
        middle.columnconfigure(1, weight=3)

        books = ttk.LabelFrame(middle, text="Books", padding=PAD)
        books.grid(row=0, column=0, sticky="nsew")
        books.rowconfigure(1, weight=1)
        books.columnconfigure(0, weight=1)

        search_row = ttk.Frame(books)
        search_row.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        search_row.columnconfigure(0, weight=1)
        search_entry = ttk.Entry(search_row, textvariable=self.var_search, width=12)
        search_entry.grid(row=0, column=0, sticky="ew")
        search_entry.bind("<Return>", lambda _e: self.on_search())
        ttk.Button(search_row, text="Search", width=8, command=self.on_search).grid(
            row=0, column=1, padx=(4, 0)
        )
        ttk.Button(search_row, text="In progress", width=11, command=self.on_load_in_progress).grid(
            row=0, column=2, padx=(4, 0)
        )

        list_wrap = ttk.Frame(books)
        list_wrap.grid(row=1, column=0, sticky="nsew")
        list_wrap.rowconfigure(0, weight=1)
        list_wrap.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(list_wrap, activestyle="none", exportselection=False)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=self.listbox.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.listbox.config(yscrollcommand=scroll.set)
        self.listbox.bind("<<ListboxSelect>>", self.on_select_book)

        plan_frame = ttk.LabelFrame(middle, text="Chapters to put on the player", padding=PAD)
        plan_frame.grid(row=0, column=1, sticky="nsew", padx=(PAD, 0))
        plan_frame.rowconfigure(0, weight=1)
        plan_frame.columnconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            plan_frame, columns=("no", "title", "len"), show="headings", selectmode="none"
        )
        self.tree.heading("no", text="#")
        self.tree.heading("title", text="Chapter")
        self.tree.heading("len", text="Length")
        self.tree.column("no", width=40, anchor="e", stretch=False)
        self.tree.column("title", width=200)
        self.tree.column("len", width=70, anchor="e", stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        tscroll = ttk.Scrollbar(plan_frame, orient="vertical", command=self.tree.yview)
        tscroll.grid(row=0, column=1, sticky="ns")
        self.tree.config(yscrollcommand=tscroll.set)
        ttk.Label(plan_frame, textvariable=self.var_summary, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )

        # --- options ---------------------------------------------------------
        options = ttk.LabelFrame(self, text="Options", padding=PAD)
        options.grid(row=2, column=0, sticky="ew", pady=(PAD, 0))
        options.columnconfigure(6, weight=1)

        ttk.Label(options, text="Playback time (h)").grid(row=0, column=0, padx=(0, 4), sticky="w")
        hours = ttk.Spinbox(
            options,
            from_=0.25,
            to=24.0,
            increment=0.25,
            width=6,
            textvariable=self.var_hours,
            command=self.refresh_plan,
        )
        hours.grid(row=0, column=1, sticky="w")
        hours.bind("<Return>", lambda _e: self.refresh_plan())
        hours.bind("<FocusOut>", lambda _e: self.refresh_plan())

        ttk.Label(options, text="kbit/s").grid(row=0, column=2, padx=(PAD, 4), sticky="w")
        ttk.Combobox(
            options,
            textvariable=self.var_bitrate,
            values=("32", "48", "64", "96", "128"),
            width=5,
            state="readonly",
        ).grid(row=0, column=3, sticky="w")

        ttk.Checkbutton(options, text="Mono", variable=self.var_mono).grid(
            row=0, column=4, padx=(PAD, 0), sticky="w"
        )
        ttk.Checkbutton(
            options,
            text="Start at current position",
            variable=self.var_trim,
            command=self.refresh_plan,
        ).grid(row=0, column=5, padx=(PAD, 0), sticky="w")

        ttk.Checkbutton(options, text="Sub-folder per book", variable=self.var_subfolder).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(2, 0)
        )
        ttk.Checkbutton(options, text="Delete old mp3s first", variable=self.var_clear).grid(
            row=1, column=2, columnspan=4, sticky="w", pady=(2, 0), padx=(PAD, 0)
        )

        ttk.Label(options, text="Save to").grid(row=2, column=0, pady=(PAD, 0), padx=(0, 4), sticky="w")
        out_entry = ttk.Entry(options, textvariable=self.var_output)
        out_entry.grid(row=2, column=1, columnspan=5, sticky="ew", pady=(PAD, 0))
        ttk.Button(options, text="Browse...", command=self.on_browse).grid(
            row=2, column=6, sticky="w", pady=(PAD, 0), padx=(4, 0)
        )

        # --- actions ---------------------------------------------------------
        actions = ttk.Frame(self)
        actions.grid(row=3, column=0, sticky="ew", pady=(PAD, 0))
        actions.columnconfigure(2, weight=1)
        self.btn_go = ttk.Button(
            actions, text="Download & convert", command=self.on_download, state="disabled"
        )
        self.btn_go.grid(row=0, column=0)
        self.btn_cancel = ttk.Button(
            actions, text="Cancel", command=self.on_cancel, state="disabled"
        )
        self.btn_cancel.grid(row=0, column=1, padx=(4, 0))
        ttk.Progressbar(
            actions, orient="horizontal", mode="determinate", maximum=1.0,
            variable=self.var_progress,
        ).grid(row=0, column=2, sticky="ew", padx=(PAD, 0))

        ttk.Label(self, textvariable=self.var_status).grid(
            row=4, column=0, sticky="w", pady=(4, 0)
        )

        log_frame = ttk.LabelFrame(self, text="Log", padding=4)
        log_frame.grid(row=5, column=0, sticky="ew", pady=(4, 0))
        log_frame.columnconfigure(0, weight=1)
        self.log_widget = tk.Text(log_frame, height=6, width=60, wrap="none", state="disabled")
        self.log_widget.grid(row=0, column=0, sticky="ew")
        lscroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_widget.yview)
        lscroll.grid(row=0, column=1, sticky="ns")
        self.log_widget.config(yscrollcommand=lscroll.set)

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
        self.log_widget.config(state="normal")
        self.log_widget.insert("end", text + "\n")
        self.log_widget.see("end")
        self.log_widget.config(state="disabled")

    def _ev_status(self, text: str) -> None:
        self.var_status.set(text)

    def _ev_progress(self, value: float) -> None:
        self.var_progress.set(max(0.0, min(1.0, value)))

    def _ev_error(self, text: str) -> None:
        self._ev_status(text.splitlines()[0] if text else "Error")
        self._ev_log("ERROR: " + text)
        messagebox.showerror(APP_NAME, text)

    def _ev_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        self.btn_connect.config(state=state)
        self.btn_cancel.config(state="normal" if busy else "disabled")
        self.btn_go.config(
            state="disabled" if busy or not (self.plan and self.plan.chapters) else "normal"
        )

    def _ev_books(self, books: List[dict]) -> None:
        self.books = books
        self.listbox.delete(0, "end")
        for book in books:
            self.listbox.insert("end", _book_label(book))
        if not books:
            self._ev_status("No books found.")

    def _ev_plan(self, plan: Optional[Plan]) -> None:
        self.plan = plan
        for row in self.tree.get_children():
            self.tree.delete(row)
        if plan is None or not plan.chapters:
            self.var_summary.set(
                "No chapters could be determined for this book."
                if plan
                else "No book selected."
            )
            self.btn_go.config(state="disabled")
            return
        for plan_chapter in plan.chapters:
            self.tree.insert(
                "",
                "end",
                values=(
                    plan_chapter.number,
                    plan_chapter.chapter.title,
                    format_duration(plan_chapter.duration),
                ),
            )
        first = plan.chapters[0].chapter
        self.var_summary.set(
            "{n} chapter(s)  -  {dur} playback  -  {size} to download\n"
            "Starting at chapter {idx}/{total} \"{title}\"  (your progress: {pos})".format(
                n=len(plan.chapters),
                dur=format_duration(plan.duration),
                size=format_size(plan.download_bytes),
                idx=plan.start_chapter_index + 1,
                total=plan.total_chapters,
                title=first.title,
                pos=format_duration(plan.current_time),
            )
        )
        self.btn_go.config(state="normal" if self.worker is None else "disabled")

    def _ev_ffmpeg(self, _payload=None) -> None:
        self._detect_ffmpeg()

    def _ev_done(self, folder: Optional[str]) -> None:
        self.worker = None
        self._ev_busy(False)
        if folder:
            self._ev_log(f"Finished: {folder}")

    def _run_async(self, func: Callable[[], None]) -> None:
        if self.worker is not None and self.worker.is_alive():
            messagebox.showinfo(APP_NAME, "Please wait for the running task to finish.")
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
            messagebox.showwarning(APP_NAME, "Please enter the server address.")
            return
        try:
            server = normalize_url(raw_server)
        except AbsError as exc:
            messagebox.showwarning(APP_NAME, str(exc))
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
            warning = "  (WARNING: unencrypted HTTP)" if client.uses_plaintext else ""
            self._post(
                "status",
                "Connected as {}.{}".format(user.get("username") or username, warning),
            )
            self._post("log", f"Connected to {client.base_url}")
            self._post("books", client.items_in_progress())
            self._post("status", "Select the book you are listening to." + warning)

        self._run_async(job)

    def _confirm_plaintext(self, server: str, sending_secret: bool) -> bool:
        """Never send credentials over plain HTTP without an explicit yes."""
        if not is_plaintext(server) or not sending_secret:
            return True
        if self.cfg.allow_plaintext_http:
            return True
        proceed = messagebox.askokcancel(
            APP_NAME,
            f"{server} is an unencrypted connection.\n\n"
            "Your password or API key would be sent over the network in plain "
            "text, where anyone on the same network can read it.\n\n"
            "Use https:// instead if your server supports it.\n\n"
            "Continue anyway?",
            icon="warning",
            default="cancel",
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
        if not messagebox.askyesno(
            APP_NAME, "Forget the saved API key and tokens on this computer?"
        ):
            return
        self.cfg.forget_credentials()
        self.cfg.save()
        self.client = None
        self.var_apikey.set("")
        self.var_password.set("")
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
        query = self.var_search.get().strip()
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

    def on_select_book(self, _event=None) -> None:
        selection = self.listbox.curselection()
        if not selection or not self.client:
            return
        book = self.books[selection[0]]
        item_id = book.get("id")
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
            messagebox.showwarning(APP_NAME, "Select a book first.")
            return
        if not self._require_ffmpeg():
            return
        output = Path(self.var_output.get().strip() or ".")
        if self.var_clear.get():
            target = output / sanitize(self.plan.title, 50) if self.var_subfolder.get() else output
            if not messagebox.askyesno(
                APP_NAME,
                f"Delete all existing .mp3 files in\n{target}\nbefore writing the new ones?",
            ):
                return
        self._save_options()

        client, plan, ffmpeg = self.client, self.plan, self.ffmpeg
        bitrate, mono = int(self.var_bitrate.get()), self.var_mono.get()
        subfolder, clear = self.var_subfolder.get(), self.var_clear.get()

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
            messagebox.showerror(APP_NAME, str(exc))

    def on_clear_cache(self) -> None:
        if not messagebox.askyesno(
            APP_NAME, "Delete all cached source files?\nThey will be re-downloaded when needed."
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
            self._post("status", "Downloading ffmpeg...")

            def on_progress(done: int, total: int) -> None:
                self._post("progress", done / total if total else 0.0)

            path = download_ffmpeg(on_progress, self.cancel)
            self.cfg.ffmpeg_path = str(path)
            self.cfg.save()
            self._post("log", f"ffmpeg installed: {path}")
            self._post("status", "ffmpeg is ready.")
            self._post("progress", 0.0)
            self._post("ffmpeg", None)

        self._run_async(job)

    def on_about(self) -> None:
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME} {__version__}\n\n"
            "Downloads the chapters you are about to listen to from Audiobookshelf\n"
            "and converts them into one mp3 per chapter for the Shokz OpenSwim.\n\n"
            f"ffmpeg: {self.ffmpeg or 'not found'}",
        )

    # -------------------------------------------------------------- helpers

    def _update_auth_mode(self) -> None:
        """Show either the user+password fields or the API-key field."""
        if self.var_authmode.get() == "API key":
            self.frame_password.grid_remove()
            self.frame_apikey.grid()
        else:
            self.frame_apikey.grid_remove()
            self.frame_password.grid()

    def _target_seconds(self) -> float:
        try:
            hours = float(self.var_hours.get().replace(",", "."))
        except ValueError:
            hours = 2.0
            self.var_hours.set("2.0")
        return max(0.25, hours) * 3600.0

    def _require_client(self) -> bool:
        if self.client is None:
            messagebox.showwarning(APP_NAME, "Connect to your Audiobookshelf server first.")
            return False
        return True

    def _require_ffmpeg(self) -> bool:
        if self.ffmpeg:
            return True
        self._detect_ffmpeg()
        if self.ffmpeg:
            return True
        messagebox.showerror(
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
    suffix = f"  [{percent * 100:.0f}%]" if isinstance(percent, (int, float)) else ""
    return f"{title}{' - ' + author if author else ''}{suffix}"


def main() -> int:
    root = tk.Tk()
    try:
        root.call("tk", "scaling", 1.2)
    except tk.TclError:
        pass
    style = ttk.Style(root)
    if "vista" in style.theme_names():
        style.theme_use("vista")
    App(root)
    root.mainloop()
    return 0
