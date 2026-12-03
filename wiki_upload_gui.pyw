"""GUI for the R&C wiki batch uploader. Double-click to start (or: pythonw wiki_upload_gui.pyw).

Looks like the NWO Asset Browser: same light/dark palettes (theme.py) and the same layout of a Sources box,
an action row with the accent button, the list | details split, and the log underneath.
"""
import json
import queue
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageTk

import theme
import wikicore as wc

STATUS_TEXT = {"pending": "", "done": "uploaded", "failed": "FAILED", "same": "already on wiki",
               "uploading": "uploading..."}
SETTINGS = Path(__file__).with_name("_settings.json")

HELP = {
    "wiki": "The wiki to upload to: a Fandom name (ratchetandclank), a Fandom address with a language\n"
            "(ratchetandclank.fandom.com/de), or any MediaWiki site's address. Press Enter or Connect.",
    "folder": "The folder with the images to upload. Subfolders are ignored.",
    "game": "The game comes from the filename (\"... from RA render.png\"), else from the article's\n"
            "categories when they name one game. This one is used when neither settles it.",
    "extra": "Added to every file's page, separated by ';'. \"Category:\" is optional.",
    "titles": "The page titles used for 'Links to' suggestions are cached for a week. This fetches them again.",
    "dark": "Dark or light colours for the whole window. Applies at once and is remembered.",
    "scan": "Read the folder again and check every image on the wiki.",
    "upload": "Upload every checked file that isn't uploaded yet. A checked file whose name is already on the\n"
              "wiki replaces that file (only when it differs); the wiki keeps its page text.",
}


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(values):
    try:
        SETTINGS.write_text(json.dumps(values, indent=2), encoding="utf-8")
    except OSError:
        pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("NWO Wiki Uploader")
        self.geometry("1400x900")
        self.minsize(1100, 640)
        appearance = load_settings().get("appearance", "")
        self.dark = appearance == "dark" if appearance in ("dark", "light") else theme.windows_prefers_dark()
        theme.apply_theme(self, ttk, self.dark)
        default = tkfont.nametofont("TkDefaultFont")
        self._accent_font = tkfont.Font(family=default.cget("family"), size=default.cget("size"), weight="bold")
        ttk.Style(self).configure("Treeview", rowheight=int(default.metrics("linespace") * 1.35) + 2)

        self.cfg = wc.load_config()
        self.an = None               # set by connect(): the Analyzer for the wiki in use
        self.connected_as = None     # the Wiki box text it was found from
        self.entries = []
        self.folder = None
        self.current = None          # Entry shown in the detail panel
        self._loading_detail = False
        self._thumb = None
        self.q = queue.Queue()
        self.busy = False
        self.busy_msg = ""

        self._build()
        theme.listen(self._tag_colors)
        self.after(50, self._pump)
        settings = load_settings()
        self.wiki_var.set(settings.get("wiki") or self.cfg["api"])
        self.wiki_box["values"] = settings.get("recent_wikis", [])
        self.connect()

    # ------------------------------------------------------------------ layout

    def _tip(self, text, *widgets):
        for w in widgets:
            theme.Tooltip(tk, w, text)

    def _build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        # Sources: the folder, the defaults every file gets, and the window's own options.
        sources = ttk.LabelFrame(self, text="Source and defaults", padding=(8, 4, 8, 6))
        sources.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        sources.columnconfigure(1, weight=1)
        wiki_lbl = ttk.Label(sources, text="Wiki  ⓘ")
        wiki_lbl.grid(row=0, column=0, sticky="w", pady=4)
        wiki_row = ttk.Frame(sources)
        wiki_row.grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        wiki_row.columnconfigure(0, weight=1)
        self.wiki_var = tk.StringVar()
        self.wiki_box = ttk.Combobox(wiki_row, textvariable=self.wiki_var)
        self.wiki_box.grid(row=0, column=0, sticky="ew")
        self.wiki_box.bind("<Return>", lambda e: self.connect())
        self.wiki_box.bind("<<ComboboxSelected>>", lambda e: self.connect())
        self.site_var = tk.StringVar(value="")
        ttk.Label(wiki_row, textvariable=self.site_var, style="Muted.TLabel").grid(row=0, column=1, padx=(10, 0))
        ttk.Button(sources, text="Connect", command=self.connect).grid(row=0, column=2, sticky="ew", pady=4)
        self._tip(HELP["wiki"], wiki_lbl, self.wiki_box)

        folder_lbl = ttk.Label(sources, text="Image folder  ⓘ")
        folder_lbl.grid(row=1, column=0, sticky="w", pady=4)
        self.folder_var = tk.StringVar()
        folder_entry = ttk.Entry(sources, textvariable=self.folder_var)
        folder_entry.grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        folder_entry.bind("<Return>", lambda e: self.scan())
        ttk.Button(sources, text="Browse…", command=self.browse).grid(row=1, column=2, sticky="ew", pady=4)
        self._tip(HELP["folder"], folder_lbl, folder_entry)

        game_lbl = ttk.Label(sources, text="Game if unclear  ⓘ")
        game_lbl.grid(row=2, column=0, sticky="w", pady=4)
        defaults = ttk.Frame(sources)
        defaults.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=4)
        defaults.columnconfigure(2, weight=1)
        self.game_var = tk.StringVar()
        self.game_box = ttk.Combobox(defaults, textvariable=self.game_var, width=30, state="readonly")
        self.game_box.grid(row=0, column=0, sticky="w")
        self.game_box.bind("<<ComboboxSelected>>", self.on_default_game)
        self._tip(HELP["game"], game_lbl, self.game_box)
        extra_lbl = ttk.Label(defaults, text="Extra categories  ⓘ")
        extra_lbl.grid(row=0, column=1, padx=(18, 8))
        self.extra_var = tk.StringVar()
        extra_entry = ttk.Entry(defaults, textvariable=self.extra_var)
        extra_entry.grid(row=0, column=2, sticky="ew")
        self.extra_var.trace_add("write", lambda *a: self._refresh_text())
        self._tip(HELP["extra"], extra_lbl, extra_entry)

        option_row = ttk.Frame(sources)
        option_row.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=(2, 0))
        refresh = ttk.Button(option_row, text="Refresh title list", command=self.refresh_titles)
        refresh.pack(side="left")
        self._tip(HELP["titles"], refresh)
        self.titles_var = tk.StringVar(value="")
        ttk.Label(option_row, textvariable=self.titles_var, style="Muted.TLabel").pack(side="left", padx=10)
        self.dark_var = tk.BooleanVar(value=self.dark)
        dark_box = ttk.Checkbutton(option_row, text="Dark mode  ⓘ", variable=self.dark_var,
                                   command=self.on_dark_mode)
        dark_box.pack(side="right")
        self._tip(HELP["dark"], dark_box)

        # Actions: scan | counts + check all/none | progress | Upload (accent) .
        actions = ttk.Frame(self)
        actions.grid(row=1, column=0, sticky="ew", padx=12, pady=6)
        actions.columnconfigure(2, weight=1)
        self.scan_btn = ttk.Button(actions, text="Scan folder", command=self.scan, state="disabled")
        self.scan_btn.grid(row=0, column=0, padx=(0, 8), sticky="ns")
        self._tip(HELP["scan"], self.scan_btn)
        status_row = ttk.Frame(actions)
        status_row.grid(row=0, column=1, padx=(0, 8), sticky="ns")
        self.status_var = tk.StringVar(value="")
        ttk.Label(status_row, textvariable=self.status_var, anchor="w").pack(side="left", padx=(0, 10))
        ttk.Button(status_row, text="Check all", command=lambda: self.set_all(True)).pack(side="left")
        ttk.Button(status_row, text="Uncheck all",
                   command=lambda: self.set_all(False)).pack(side="left", padx=(6, 0))
        self.prog = ttk.Progressbar(actions, mode="determinate", maximum=1, value=0)
        self.prog.grid(row=0, column=2, sticky="nsew", padx=(0, 4))
        self.upload_btn = tk.Button(actions, text="Upload checked files", command=self.upload, state="disabled",
                                    font=self._accent_font, relief="flat", borderwidth=0, padx=18, pady=6,
                                    cursor="hand2")
        theme.track(self.upload_btn, foreground="select_fg", disabledforeground="accent_disabled",
                    background="accent", activebackground="accent_active", activeforeground="select_fg")
        self.upload_btn.grid(row=0, column=3, padx=(4, 0), sticky="ns")
        self._tip(HELP["upload"], self.upload_btn)

        # Main area: (file list | details) over the log.
        main = ttk.Panedwindow(self, orient="vertical")
        main.grid(row=2, column=0, sticky="nsew", padx=12, pady=(6, 12))
        pan = ttk.Panedwindow(main, orient="horizontal")
        main.add(pan, weight=6)

        # left: file list
        left = ttk.Frame(pan)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        cols = ("inc", "file", "subject", "kind", "game", "notes")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="extended")
        for c, text, w, st in [("inc", "Up", 36, False), ("file", "File", 240, True),
                               ("subject", "Links to", 150, True), ("kind", "Kind", 80, False),
                               ("game", "Game", 50, False), ("notes", "Notes", 320, True)]:
            self.tree.heading(c, text=text)
            self.tree.column(c, width=w, stretch=st, anchor="center" if c in ("inc", "game") else "w")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<space>", lambda e: self.toggle_selected())
        pan.add(left, weight=3)

        # right: preview, the selected file's fields, its page text
        right = ttk.Frame(pan, padding=(10, 0, 0, 0))
        thumb_box = tk.Frame(right, height=230, borderwidth=0, highlightthickness=0)
        thumb_box.pack_propagate(False)
        thumb_box.pack(fill="x", pady=(0, 6))
        theme.track(thumb_box, background="canvas")
        self.thumb_lbl = tk.Label(thumb_box, anchor="center", borderwidth=0, text="(no file selected)")
        theme.track(self.thumb_lbl, background="canvas", foreground="tile_text")
        self.thumb_lbl.pack(fill="both", expand=True)
        form = ttk.LabelFrame(right, text="Selected file", padding=(8, 4, 8, 6))
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        self.upname_var = tk.StringVar()
        self.subject_var = tk.StringVar()
        self.kind_var = tk.StringVar()
        self.egame_var = tk.StringVar()
        self.inc_var = tk.BooleanVar()

        ttk.Label(form, text="Upload as").grid(row=0, column=0, sticky="w")
        self.upname_entry = ttk.Entry(form, textvariable=self.upname_var)
        self.upname_entry.grid(row=0, column=1, sticky="ew", padx=(8, 0), pady=3)
        ttk.Label(form, text="Links to").grid(row=1, column=0, sticky="w")
        self.subject_box = ttk.Combobox(form, textvariable=self.subject_var)
        self.subject_box.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=3)
        self.subject_box.bind("<<ComboboxSelected>>", self.on_suggestion)
        ttk.Label(form, text="Kind").grid(row=2, column=0, sticky="w")
        self.kind_box = ttk.Combobox(form, textvariable=self.kind_var, state="readonly",
                                     values=list(self.cfg["kinds"]))
        self.kind_box.grid(row=2, column=1, sticky="w", padx=(8, 0), pady=3)
        self.kind_box.bind("<<ComboboxSelected>>", self.on_kind)
        ttk.Label(form, text="Game").grid(row=3, column=0, sticky="w")
        self.egame_box = ttk.Combobox(form, textvariable=self.egame_var, state="readonly", width=30)
        self.egame_box.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=3)
        self.egame_box.bind("<<ComboboxSelected>>", self.on_game)
        btns = ttk.Frame(form)
        btns.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        ttk.Checkbutton(btns, text="Upload this file", variable=self.inc_var,
                        command=self.on_include).pack(side="left")
        ttk.Button(btns, text="Recheck on wiki", command=self.recheck).pack(side="left", padx=(12, 6))
        ttk.Button(btns, text="Reset page text", command=self.reset_text).pack(side="left")
        for w in (self.upname_entry, self.subject_box):
            w.bind("<Return>", lambda e: self.recheck())
            w.bind("<FocusOut>", lambda e: self.recheck(only_if_changed=True))

        self.notes_lbl = ttk.Label(right, text="", wraplength=480, justify="left")
        self.notes_lbl.pack(fill="x", pady=6)
        text_box = ttk.LabelFrame(right, text="Page text", padding=(8, 2, 8, 8))
        text_box.pack(fill="both", expand=True)
        ttk.Label(text_box, text="Edit freely; editing stops auto-updates for this file.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        text_frame, self.text = theme.themed_scrolled_text(text_box, tk, ttk, height=10, wrap="word",
                                                           font=("Consolas", 10), undo=True)
        text_frame.pack(fill="both", expand=True)
        self.text.bind("<<Modified>>", self.on_text_modified)
        pan.add(right, weight=2)

        log_frame, self.logbox = theme.themed_scrolled_text(main, tk, ttk, height=5, font=("Consolas", 9),
                                                            state="disabled", wrap="none")
        main.add(log_frame, weight=1)
        self._tag_colors()

    def _tag_colors(self):
        """Row and log-line colours; tags aren't widget options, so each theme switch sets them again."""
        c = theme.color
        self.tree.tag_configure("warn", background=c("row_warn"), foreground=c("fg"))
        self.tree.tag_configure("error", background=c("row_error"), foreground=c("fg"))
        self.tree.tag_configure("done", background=c("row_done"), foreground=c("ok"))
        self.tree.tag_configure("same", foreground=c("muted"))
        self.tree.tag_configure("failed", background=c("row_failed"), foreground=c("fg"))
        for tag, token in (("error", "error"), ("success", "ok"), ("muted", "muted")):
            self.logbox.tag_configure(tag, foreground=c(token))

    def on_dark_mode(self):
        self.dark = self.dark_var.get()
        save_settings({**load_settings(), "appearance": "dark" if self.dark else "light"})
        theme.apply_theme(self, ttk, self.dark)

    # ------------------------------------------------------------------ background work

    def run_bg(self, fn, done=None, msg=None):
        if self.busy:
            messagebox.showinfo("Busy", "Still working on the previous step, one moment.")
            return
        self.busy = True
        self.busy_msg = msg or "Working..."
        self._sync_status()
        if msg:
            self.log(msg, "muted")
        self.config(cursor="watch")

        def work():
            try:
                res = fn()
                self.q.put(("done", done, res))
            except Exception as ex:  # noqa: BLE001
                self.q.put(("error", ex, traceback.format_exc()))
        threading.Thread(target=work, daemon=True).start()

    def _pump(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self.log(item[1], item[2])
                elif kind == "call":
                    item[1]()
                elif kind == "done":
                    self.busy = False
                    self.busy_msg = ""
                    self.config(cursor="")
                    self._sync_status()
                    if item[1]:
                        item[1](item[2])
                elif kind == "error":
                    self.busy = False
                    self.busy_msg = ""
                    self.config(cursor="")
                    self._sync_status()
                    self.log(item[2], "error")
                    messagebox.showerror("Error", str(item[1]))
        except queue.Empty:
            pass
        self.after(50, self._pump)

    def log_threadsafe(self, msg, tag=None):
        self.q.put(("log", msg, tag))

    def ui(self, fn):
        self.q.put(("call", fn))

    def log(self, msg, tag=None):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n", (tag,) if tag else ())
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _sync_status(self):
        """The action row's text: what is running, otherwise the file counts."""
        if self.busy_msg:
            self.status_var.set(self.busy_msg)
            return
        if not self.entries:
            self.status_var.set("Pick a folder (Browse…)." if self.scan_btn["state"] == "normal" else "")
            return
        todo = [e for e in self.entries if e.status != "done"]
        checked = sum(e.include and e.status in ("pending", "failed") for e in self.entries)
        look = sum(e.worst != "ok" for e in todo if e.status == "pending")
        done = len(self.entries) - len(todo)
        parts = [f"{len(self.entries)} images", f"{checked} checked"]
        if look:
            parts.append(f"{look} need a look")
        if done:
            parts.append(f"{done} uploaded")
        self.status_var.set(", ".join(parts))

    # ------------------------------------------------------------------ wiki setup

    def connect(self):
        """Find the wiki typed in the Wiki box and load its games and titles; the folder is scanned again."""
        text = self.wiki_var.get().strip()
        if not text:
            return
        if self.an and text in (self.an.api, self.connected_as):
            return

        def work():
            api, _ = wc.find_wiki(text)
            an = wc.Analyzer(self.cfg, log=self.log_threadsafe, api=api)
            an.load()
            return an
        self.run_bg(work, done=lambda an: self._wiki_loaded(an, text), msg=f"Connecting to {text} ...")

    def _wiki_loaded(self, an, text):
        old_default = self.code_from_label(self.game_var.get())
        self.an, self.connected_as = an, text
        settings = load_settings()
        recent = [text] + [w for w in settings.get("recent_wikis", []) if w != text]
        save_settings({**settings, "wiki": text, "recent_wikis": recent[:10]})
        self.wiki_box["values"] = recent[:10]
        self.site_var.set(f"{an.site_name}  ({an.api})")
        self.title(f"NWO Wiki Uploader - {an.site_name}")
        labels = [self.game_label(c) for c in an.games]
        self.game_box["values"] = labels
        self.egame_box["values"] = labels
        self.game_box["state"] = self.egame_box["state"] = "readonly" if labels else "disabled"
        default = old_default if old_default in an.games else "ra" if "ra" in an.games else None
        self.game_var.set(self.game_label(default) if default else "")
        self.scan_btn["state"] = "normal"
        self.titles_var.set(f"{len(an.games)} games, {len(an.titles):,} page titles")
        self.entries, self.current = [], None
        self.tree.delete(*self.tree.get_children())
        self._sync_status()
        self.log(f"Ready: {an.site_name}, {len(an.games)} games, {len(an.titles)} page titles.", "success")
        if self.folder_var.get().strip() and Path(self.folder_var.get().strip('" ')).is_dir():
            self.scan()

    def refresh_titles(self):
        if not self.an:
            return
        def done(_):
            self.titles_var.set(f"{len(self.an.games)} games, {len(self.an.titles):,} page titles")
            self.log(f"Title list refreshed ({len(self.an.titles)} titles).", "success")
        self.run_bg(lambda: self.an.load(refresh_titles=True), done=done, msg="Refreshing page titles...")

    def game_label(self, code):
        return f"{code} - {self.an.games[code]['shortname']}"

    def code_from_label(self, label):
        return label.split(" - ", 1)[0] if label else None


    # ------------------------------------------------------------------ scanning

    def browse(self):
        d = filedialog.askdirectory(initialdir=self.folder_var.get() or None)
        if d:
            self.folder_var.set(str(Path(d)))
            self.scan()

    def scan(self):
        folder = Path(self.folder_var.get().strip('" '))
        if not folder.is_dir():
            messagebox.showerror("Folder", "That folder doesn't exist.")
            return
        self.folder = folder
        game = self.code_from_label(self.game_var.get())
        done = wc.read_log(folder)
        self.run_bg(lambda: self.an.scan(folder, default_game=game, done_names=done),
                    done=self._scanned, msg=f"Scanning {folder} ...")

    def _scanned(self, entries):
        self.entries = entries
        self.current = None
        self.tree.delete(*self.tree.get_children())
        for i, e in enumerate(entries):
            self.tree.insert("", "end", iid=str(i))
            self.update_row(e)
        n_warn = sum(e.worst != "ok" and e.status == "pending" for e in entries)
        self.log(f"Found {len(entries)} images; {n_warn} need a look (yellow/red).")
        self.upload_btn["state"] = "normal" if entries else "disabled"
        if entries:
            self.tree.selection_set("0")

    def update_row(self, e):
        i = str(self.entries.index(e))
        if e.status in ("done", "same", "failed"):
            tags = (e.status,)
        else:
            tags = (e.worst,) if e.worst != "ok" else ()
        notes = STATUS_TEXT.get(e.status, "")
        if e.replace and e.status == "pending":
            notes = "replaces wiki file"
        shown = [t for lvl, t in e.notes if lvl != "info" or not notes]
        notes = "; ".join(([notes] if notes else []) + shown)
        name = e.upload_name + ("" if e.upload_name == e.path.name else f"  (from {e.path.name})")
        self.tree.item(i, values=("☑" if e.include else "☐", name, e.subject, e.kind or "?",
                                  e.game or "?", notes), tags=tags)
        self._sync_status()

    # ------------------------------------------------------------------ selection & editing

    def selected_entries(self):
        return [self.entries[int(i)] for i in self.tree.selection()]

    def on_tree_click(self, ev):
        if self.tree.identify_column(ev.x) == "#1" and self.tree.identify_region(ev.x, ev.y) == "cell":
            row = self.tree.identify_row(ev.y)
            if row:
                e = self.entries[int(row)]
                self.set_include(e, not e.include)
                return "break"

    def toggle_selected(self):
        sel = self.selected_entries()
        if sel:
            val = not sel[0].include
            for e in sel:
                self.set_include(e, val)

    def set_include(self, e, val):
        if val and e.status in ("done", "same", "uploading"):
            return
        e.include, e.include_locked = val, True
        self.update_row(e)
        if e is self.current:
            self.inc_var.set(val)

    def set_all(self, val):
        for e in self.entries:
            self.set_include(e, val)

    def on_select(self, _=None):
        sel = self.selected_entries()
        if not sel:
            return
        self.show_detail(sel[0])

    def show_detail(self, e):
        self._loading_detail = True
        self.current = e
        self.upname_var.set(e.upload_name)
        self.subject_var.set(e.subject)
        self.subject_box["values"] = [t + ("   (redirect)" if r else "") for t, r in e.suggestions]
        self.kind_var.set(e.kind or "")
        self.egame_var.set(self.game_label(e.game) if e.game in self.an.games else "")
        self.inc_var.set(e.include)
        icons = {"info": "ℹ", "warn": "⚠", "error": "✖"}
        notes = [f"{icons[l]} {t}" for l, t in e.notes]
        if e.kind_reason:
            notes.insert(0, f"ℹ kind from {e.kind_reason}")
        if e.game_reason and e.game:
            notes.insert(0, f"ℹ game from {e.game_reason}")
        if e.replace:
            notes.append("ℹ the page text below is only used for new files, so it is not used here")
        self.notes_lbl["text"] = "\n".join(notes)
        self._show_text(e)
        self._loading_detail = False
        self._show_thumb(e.path)

    def _show_text(self, e):
        self._loading_detail = True
        self.text.delete("1.0", "end")
        try:
            self.text.insert("1.0", self.an.page_text(e, self.extra_categories()))
        except Exception as ex:  # noqa: BLE001
            self.text.insert("1.0", f"(could not build text: {ex})")
        self.text.edit_modified(False)
        self._loading_detail = False

    def _show_thumb(self, path):
        try:
            im = Image.open(path)
            im.thumbnail((520, 230))
            self._thumb = ImageTk.PhotoImage(im)
            self.thumb_lbl.configure(image=self._thumb, text="")
        except Exception:  # noqa: BLE001
            self._thumb = None
            self.thumb_lbl.configure(image="", text="(no preview)")

    def extra_categories(self):
        return [c.strip().removeprefix("Category:") for c in self.extra_var.get().split(";") if c.strip()]

    def _refresh_text(self):
        if self.current and self.current.custom_text is None:
            self._show_text(self.current)

    def on_text_modified(self, _=None):
        if self.text.edit_modified() and not self._loading_detail and self.current:
            self.current.custom_text = self.text.get("1.0", "end-1c").rstrip() + "\n"
            self.text.edit_modified(False)

    def reset_text(self):
        if self.current:
            self.current.custom_text = None
            self._show_text(self.current)

    def on_include(self):
        if self.current:
            self.set_include(self.current, self.inc_var.get())

    def on_kind(self, _=None):
        e = self.current
        if e:
            for x in self.selected_entries() or [e]:
                x.kind = self.kind_var.get()
                x.kind_locked, x.kind_reason = True, "your choice"
            self.recheck(force=True)   # category may change -> re-check it exists

    def on_game(self, _=None):
        e = self.current
        if e:
            for x in self.selected_entries() or [e]:
                x.game = self.code_from_label(self.egame_var.get())
                x.game_source, x.game_reason = "you", "your choice"
            self.recheck(force=True)

    def on_default_game(self, _=None):
        """A new 'game if unclear': rows that used the old one pick again."""
        code = self.code_from_label(self.game_var.get())
        for e in self.entries:
            e.default_game = code
        redo = [e for e in self.entries if e.game_source == "default" and e.status != "uploading"]
        if redo:
            self.run_bg(lambda: self.an.analyse(redo), done=lambda _: self._rechecked(redo),
                        msg=f"Updating {len(redo)} rows for the new game...")

    def on_suggestion(self, _=None):
        e = self.current
        if not e:
            return
        new = self.subject_var.get().replace("   (redirect)", "")
        self.subject_var.set(new)
        old = e.subject
        # rename the upload too: "Sandshark spawner from RA render.png" -> "Sandshark nest ..."
        if self.upname_var.get().lower().startswith(old.lower()):
            self.upname_var.set(new + self.upname_var.get()[len(old):])
        self.recheck()

    def recheck(self, only_if_changed=False, force=False):
        e = self.current
        if not e or self._loading_detail:
            return
        subj = self.subject_var.get().strip()
        up = self.upname_var.get().strip()
        changed = subj != e.subject or up != e.upload_name
        if only_if_changed and not changed:
            return
        if subj != e.subject:            # new page -> detect the kind again
            e.kind_locked, e.kind_reason, e.kind = False, "", None
        e.subject, e.upload_name = subj, up
        targets = [x for x in self.selected_entries() if x is not e] + [e] if force else [e]
        self.run_bg(lambda: self.an.analyse(targets), done=lambda _: self._rechecked(targets),
                    msg=f"Checking {subj} ...")

    def _rechecked(self, targets):
        for e in targets:
            self.update_row(e)
        if self.current in targets:
            self.show_detail(self.current)

    # ------------------------------------------------------------------ upload

    def upload(self):
        todo = [e for e in self.entries if e.include and e.status in ("pending", "failed")]
        if not todo:
            messagebox.showinfo("Upload", "No checked files to upload.")
            return
        bad = [e for e in todo if not e.kind or (not e.game and self.an.games)]
        if bad and not messagebox.askyesno(
                "Missing info", f"{len(bad)} checked files have no kind or game "
                                f"(e.g. {bad[0].upload_name}). Upload them anyway?"):
            return
        warn = [e for e in todo if e.worst != "ok"]
        repl = [e for e in todo if e.replace]
        msg = f"Upload {len(todo)} files to {self.an.site_name}?"
        if repl:
            msg += (f"\n\n{len(repl)} of them replace a file already on the wiki"
                    f" (e.g. {repl[0].upload_name}); those keep their page text.")
        if warn:
            msg += f"\n\n{len(warn)} of them still have warnings (yellow/red rows)."
        if not messagebox.askyesno("Upload", msg):
            return
        extra = self.extra_categories()
        texts = {id(e): self.an.page_text(e, extra) for e in todo}
        self.prog.configure(maximum=len(todo), value=0)
        folder = self.folder

        def work():
            w = self.an.wiki
            if not w.csrf:
                user, pw = wc.load_credentials(self.an.api)
                self.log_threadsafe(f"Logged in to {self.an.site_name} as {w.login(user, pw)}")
            ok = fail = 0
            for n, e in enumerate(todo, 1):
                e.status = "uploading"
                self.ui(lambda e=e: self.update_row(e))
                try:
                    comment = self.cfg.get("reupload_comment") or self.cfg["comment"] if e.replace \
                        else self.cfg["comment"]
                    good, why = w.upload(e.path, e.upload_name, texts[id(e)], comment, replace=e.replace)
                except Exception as ex:  # noqa: BLE001  (network hiccup: mark failed, keep going)
                    good, why = False, f"{type(ex).__name__}: {ex}"
                wc.append_log(folder, good, e.path.name, why, uploaded_as=e.upload_name)
                if good:
                    ok += 1
                    e.status, e.include, e.logged, e.replace = "done", False, True, False
                    self.log_threadsafe(f"{'REPL' if why == 'replaced' else 'OK  '}  {e.upload_name}", "success")
                else:
                    fail += 1
                    e.status = "failed"
                    e.notes.append(("error", why))
                    self.log_threadsafe(f"FAIL  {e.upload_name}: {why}", "error")
                self.ui(lambda e=e, n=n: (self.update_row(e), self.prog.configure(value=n)))
                time.sleep(self.cfg.get("delay_seconds", 1))
            return ok, fail

        def done(res):
            ok, fail = res
            self.log(f"Done: {ok} uploaded, {fail} failed.", "error" if fail else "success")
            if self.current:
                self.show_detail(self.current)
            messagebox.showinfo("Upload", f"{ok} uploaded, {fail} failed."
                                + ("\nFailed rows are red; fix and press Upload again to retry." if fail else ""))

        self.run_bg(work, done=done, msg=f"Uploading {len(todo)} files...")


if __name__ == "__main__":
    App().mainloop()
