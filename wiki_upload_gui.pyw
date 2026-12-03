"""GUI for the R&C wiki batch uploader. Double-click to start (or: pythonw wiki_upload_gui.pyw).

Looks like the NWO Asset Browser: same light/dark palettes (theme.py) and the same layout of a Sources box,
an action row with the accent button, the list | details split, and the log underneath.
"""
import io
import json
import queue
import subprocess
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageTk

import theme
import wikicore as wc

try:                                  # optional: renders SVG previews (pip install pymupdf)
    import pymupdf as fitz
except ImportError:
    fitz = None

STATUS_TEXT = {"pending": "", "done": "uploaded", "failed": "FAILED", "same": "already on wiki",
               "uploading": "uploading..."}
SETTINGS = Path(__file__).with_name("_settings.json")
LOG_DIR = Path(__file__).with_name("_logs")     # the window's log, one file per day
LOG_KEEP_DAYS = 30
RECENT = 10                                     # recent wikis / folders kept in the dropdowns
# File list columns: (id, heading, width at 100% UI scale, stretches)
COLUMNS = [("inc", "Up", 36, False), ("file", "File", 240, True), ("subject", "Links to", 150, True),
           ("kind", "Kind", 80, False), ("game", "Game", 50, False), ("notes", "Notes", 320, True)]
THUMB_HEIGHT = 230
EDITED = "✎ page text edited"

HELP = {
    "wiki": "The wiki to upload to: a Fandom name (ratchetandclank), a Fandom address with a language\n"
            "(ratchetandclank.fandom.com/de), or any MediaWiki site's address. Press Enter or Connect.",
    "folder": "The folder with the images to upload. Subfolders are skipped unless 'Include subfolders' is on.",
    "subfolders": "Also take the images in subfolders (and their subfolders). Each is uploaded under its own\n"
                  "file name, so two files of the same name in different folders clash (red).",
    "summary": "The edit summary for every upload. Leave it empty for config.yaml's: 'comment' for new files,\n"
               "'reupload_comment' for replacements.",
    "filter": "Show only rows that need a look: yellow or red ones that aren't uploaded yet, and failed ones.",
    "game": "The game comes from the filename (\"... from RA render.png\"), else from the article's\n"
            "categories when they name one game. This one is used when neither settles it.",
    "extra": "Added to every file's page, separated by ';'. \"Category:\" is optional.",
    "titles": "The page titles used for 'Links to' suggestions are cached for a week. This fetches them again.",
    "dark": "Dark or light colours for the whole window. Applies at once and is remembered.",
    "scale": "Make all text and controls bigger or smaller. Applies at once and is remembered.",
    "open": "Open this file's page on the wiki in your browser.",
    "explorer": "Show this file in Windows Explorer.",
    "scan": "Read the folder again and check every image on the wiki.",
    "upload": "Upload every checked file that isn't uploaded yet. A checked file whose name is already on the\n"
              "wiki replaces that file (only when it differs); the wiki keeps its page text.\n"
              "While uploading this button stops the upload after the current file.",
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


def update_settings(**values):
    save_settings({**load_settings(), **values})


def remember_recent(settings, key, value):
    """settings[key] with value moved to the front, at most RECENT long (the list is also returned)."""
    recent = [value] + [v for v in settings.get(key, []) if v != value]
    settings[key] = recent[:RECENT]
    return settings[key]


def wiki_settings(settings, api):
    """What was last used on one wiki: {'game': code, 'extra': 'Cat A; Cat B'} (may be empty)."""
    return (settings.get("per_wiki") or {}).get(api) or {}


def set_wiki_settings(settings, api, **values):
    per = settings.setdefault("per_wiki", {})
    per[api] = {**per.get(api, {}), **values}
    return settings


def prune_logs(folder, keep_days=LOG_KEEP_DAYS, now=None):
    """Delete the window's day logs older than keep_days."""
    cutoff = (now or time.time()) - keep_days * 86400
    for f in Path(folder).glob("*.txt") if Path(folder).is_dir() else ():
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def svg_image(path, size):
    """An SVG drawn to fit size (PyMuPDF), or None when PyMuPDF isn't installed."""
    if not fitz:
        return None
    with fitz.open(path) as doc:
        page = doc[0]
        zoom = min(size[0] / max(page.rect.width, 1), size[1] / max(page.rect.height, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=True)
        return Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("NWO Wiki Uploader")
        settings = load_settings()
        self.geometry(settings.get("geometry") or "1400x900")
        self.minsize(1100, 640)
        if settings.get("zoomed"):
            self.state("zoomed")
        appearance = settings.get("appearance", "")
        self.dark = appearance == "dark" if appearance in ("dark", "light") else theme.windows_prefers_dark()
        theme.apply_theme(self, ttk, self.dark)
        scale = settings.get("ui_scale", "100%")
        self.ui_scale_var = tk.StringVar(value=scale if scale in theme.UI_SCALES else "100%")
        # Fonts of this window's own (page text, log): they follow the UI scale like Tk's named fonts.
        self.mono_font = tkfont.Font(family="Consolas", size=10)
        self.log_font = tkfont.Font(family="Consolas", size=9)
        self._scale = theme.apply_ui_scale(self, ttk, int(self.ui_scale_var.get().rstrip("%")))
        self._log_file = None
        try:
            LOG_DIR.mkdir(exist_ok=True)
            prune_logs(LOG_DIR)
            self._log_file = LOG_DIR / time.strftime("%Y-%m-%d.txt")
        except OSError:
            pass

        self.cfg = wc.load_config()
        self.an = None               # set by connect(): the Analyzer for the wiki in use
        self.connected_as = None     # the Wiki box text it was found from
        self.entries = []
        self.folder = None
        self.current = None          # Entry shown in the detail panel
        self._loading_detail = False
        self.q = queue.Queue()
        self.busy = False
        self.busy_msg = ""
        self.uploading = False
        self.stop = threading.Event()
        self._close_when_done = False
        self._sort = (None, False)   # (column, descending)
        self._thumb_token = 0        # newest preview request; older ones are dropped when they finish
        self._thumbs = []            # PhotoImages on screen (Tk forgets an image nobody holds)
        self._iid = {}               # id(entry) -> its row's iid in the file list
        self._default_label = ""     # 'Game if unclear' as last applied (to undo a refused change)

        self._build()
        self._apply_scale_to_widgets()
        theme.listen(self._tag_colors)
        self.after(50, self._pump)
        self.wiki_var.set(settings.get("wiki") or self.cfg["api"])
        self.wiki_box["values"] = settings.get("recent_wikis", [])
        self.folder_box["values"] = settings.get("recent_folders", [])
        if settings.get("folder"):
            self.folder_var.set(settings["folder"])
        sashes = settings.get("sashes") or {}
        if sashes:
            self.after(300, lambda: self._restore_sashes(sashes))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.log("--- window opened", "muted")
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
        self.folder_box = ttk.Combobox(sources, textvariable=self.folder_var)
        self.folder_box.grid(row=1, column=1, sticky="ew", padx=6, pady=4)
        self.folder_box.bind("<Return>", lambda e: self.scan())
        self.folder_box.bind("<<ComboboxSelected>>", lambda e: self.scan())
        ttk.Button(sources, text="Browse…", command=self.browse).grid(row=1, column=2, sticky="ew", pady=4)
        self._tip(HELP["folder"] + "\nRecent folders are in the dropdown.", folder_lbl, self.folder_box)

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
        self.extra_var.trace_add("write", lambda *a: self.on_extra())
        self._tip(HELP["extra"], extra_lbl, extra_entry)

        summary_lbl = ttk.Label(sources, text="Edit summary  ⓘ")
        summary_lbl.grid(row=3, column=0, sticky="w", pady=4)
        self.summary_var = tk.StringVar()
        summary_entry = ttk.Entry(sources, textvariable=self.summary_var)
        summary_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=4)
        self._tip(HELP["summary"], summary_lbl, summary_entry)

        option_row = ttk.Frame(sources)
        option_row.grid(row=4, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=(2, 0))
        self.sub_var = tk.BooleanVar(value=bool(load_settings().get("subfolders")))
        sub_box = ttk.Checkbutton(option_row, text="Include subfolders  ⓘ", variable=self.sub_var,
                                  command=self.on_subfolders)
        sub_box.pack(side="left", padx=(0, 16))
        self._tip(HELP["subfolders"], sub_box)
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
        scale_row = ttk.Frame(option_row)
        scale_row.pack(side="right", padx=(0, 18))
        scale_lbl = ttk.Label(scale_row, text="UI scale  ⓘ")
        scale_lbl.pack(side="left", padx=(0, 6))
        scale_box = ttk.Combobox(scale_row, textvariable=self.ui_scale_var, values=theme.UI_SCALES,
                                 state="readonly", width=6)
        scale_box.pack(side="left")
        scale_box.bind("<<ComboboxSelected>>", lambda e: self.on_ui_scale())
        self._tip(HELP["scale"], scale_lbl, scale_box)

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
        self.filter_var = tk.BooleanVar(value=False)
        filter_box = ttk.Checkbutton(status_row, text="Only rows that need a look", variable=self.filter_var,
                                     command=self.apply_view)
        filter_box.pack(side="left", padx=(14, 0))
        self._tip(HELP["filter"], filter_box)
        self.prog = ttk.Progressbar(actions, mode="determinate", maximum=1, value=0)
        self.prog.grid(row=0, column=2, sticky="nsew", padx=(0, 4))
        self.upload_btn = tk.Button(actions, text="Upload checked files", command=self.upload, state="disabled",
                                    font="AccentButtonFont", relief="flat", borderwidth=0, padx=18, pady=6,
                                    cursor="hand2")
        theme.track(self.upload_btn, foreground="select_fg", disabledforeground="accent_disabled",
                    background="accent", activebackground="accent_active", activeforeground="select_fg")
        self.upload_btn.grid(row=0, column=3, padx=(4, 0), sticky="ns")
        self._tip(HELP["upload"], self.upload_btn)

        # Main area: (file list | details) over the log.
        self.main_pane = main = ttk.Panedwindow(self, orient="vertical")
        main.grid(row=2, column=0, sticky="nsew", padx=12, pady=(6, 12))
        self.list_pane = pan = ttk.Panedwindow(main, orient="horizontal")
        main.add(pan, weight=6)

        # left: file list
        left = ttk.Frame(pan)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self._headings = {}
        self.tree = ttk.Treeview(left, columns=[c[0] for c in COLUMNS], show="headings", selectmode="extended")
        for c, text, w, st in COLUMNS:
            self._headings[c] = text
            self.tree.heading(c, text=text, command=lambda c=c: self.sort_by(c))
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
        self.thumb_box = thumb_box = tk.Frame(right, height=THUMB_HEIGHT, borderwidth=0, highlightthickness=0)
        thumb_box.pack_propagate(False)
        thumb_box.pack(fill="x", pady=(0, 6))
        theme.track(thumb_box, background="canvas")
        self.thumb_cells = []        # [(frame, image label, caption label)]: local file, wiki's file
        for _ in range(2):
            cell = tk.Frame(thumb_box, borderwidth=0, highlightthickness=0)
            theme.track(cell, background="canvas")
            img = tk.Label(cell, anchor="center", borderwidth=0)
            cap = tk.Label(cell, anchor="center", borderwidth=0)
            for w in (img, cap):
                theme.track(w, background="canvas", foreground="tile_text")
            cap.pack(side="bottom", fill="x")
            img.pack(fill="both", expand=True)
            self.thumb_cells.append((cell, img, cap))
        self.thumb_cells[0][0].pack(side="left", fill="both", expand=True)
        self.thumb_cells[0][1].configure(text="(no file selected)")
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
        links = ttk.Frame(form)
        links.grid(row=5, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        open_btn = ttk.Button(links, text="Open on wiki", command=self.open_on_wiki)
        open_btn.pack(side="left")
        self._tip(HELP["open"], open_btn)
        explorer_btn = ttk.Button(links, text="Show in Explorer", command=self.show_in_explorer)
        explorer_btn.pack(side="left", padx=(6, 0))
        self._tip(HELP["explorer"], explorer_btn)
        for w in (self.upname_entry, self.subject_box):
            w.bind("<Return>", lambda e: self.recheck())
            w.bind("<FocusOut>", lambda e: self.recheck(only_if_changed=True))

        self.notes_lbl = ttk.Label(right, text="", wraplength=480, justify="left")
        self.notes_lbl.pack(fill="x", pady=6)
        # wrap the notes at the panel's width, whatever the window size and UI scale
        right.bind("<Configure>", lambda e: self.notes_lbl.configure(wraplength=max(200, e.width - 20)), add="+")
        text_box = ttk.LabelFrame(right, text="Page text", padding=(8, 2, 8, 8))
        text_box.pack(fill="both", expand=True)
        ttk.Label(text_box, text="Edit freely; editing stops auto-updates for this file.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 4))
        text_frame, self.text = theme.themed_scrolled_text(text_box, tk, ttk, height=10, wrap="word",
                                                           font=self.mono_font, undo=True)
        text_frame.pack(fill="both", expand=True)
        self.text.bind("<<Modified>>", self.on_text_modified)
        pan.add(right, weight=2)

        log_frame, self.logbox = theme.themed_scrolled_text(main, tk, ttk, height=5, font=self.log_font,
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

    def on_ui_scale(self):
        self._scale = theme.apply_ui_scale(self, ttk, int(self.ui_scale_var.get().rstrip("%")))
        update_settings(ui_scale=self.ui_scale_var.get())
        self._apply_scale_to_widgets()
        if self.current:
            self._show_thumb(self.current)

    def _apply_scale_to_widgets(self):
        """What Tk's named fonts don't cover: this window's own fonts, column widths, the preview's height."""
        f = self._scale
        self.mono_font.configure(size=max(6, round(10 * f)))
        self.log_font.configure(size=max(6, round(9 * f)))
        for c, _, w, _ in COLUMNS:
            self.tree.column(c, width=round(w * f), minwidth=round(min(w, 36) * f))
        self.thumb_box.configure(height=round(THUMB_HEIGHT * min(f, 1)))   # bigger text needs the room more

    def _restore_sashes(self, sashes):
        try:
            if sashes.get("list"):
                self.list_pane.sashpos(0, sashes["list"])
            if sashes.get("log"):
                self.main_pane.sashpos(0, sashes["log"])
        except tk.TclError:
            pass

    def _remember_layout(self):
        """Window size and divider positions, for next time."""
        try:
            zoomed = self.state() == "zoomed"
            values = dict(zoomed=zoomed, sashes={"list": self.list_pane.sashpos(0), "log": self.main_pane.sashpos(0)})
            if not zoomed:
                values["geometry"] = self.geometry()
            update_settings(**values)
        except tk.TclError:
            pass

    def _quit(self):
        self._remember_layout()
        self.destroy()

    def refuse_if_busy(self):
        """True (after saying so) while a scan, check or upload runs: a change now couldn't be checked."""
        if self.busy:
            what = "an upload" if self.uploading else "the previous step"
            messagebox.showinfo("Busy", f"Still working on {what}; change it again when that's done.")
        return self.busy

    # ------------------------------------------------------------------ background work

    def run_bg(self, fn, done=None, msg=None, on_error=None):
        """Run fn in the background; then done(result) here, or on_error() if it raised (after the error
        is shown), so whatever the step changed in the window can be put back."""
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
                self.q.put(("error", ex, traceback.format_exc(), on_error))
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
                    if item[3]:
                        item[3]()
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
        if self._log_file:          # kept in _logs\<day>.txt, so errors survive closing the window
            try:
                with self._log_file.open("a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%H:%M:%S')}  {msg}\n")
            except OSError:
                self._log_file = None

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
        self.wiki_box["values"] = remember_recent(settings, "recent_wikis", text)
        settings["wiki"] = text
        save_settings(settings)
        mine = wiki_settings(settings, an.api)     # what was last used on this wiki
        self.site_var.set(f"{an.site_name}  ({an.api})")
        self.title(f"NWO Wiki Uploader - {an.site_name}")
        self.kind_box["values"] = list(an.cfg["kinds"])
        labels = [self.game_label(c) for c in an.games]
        self.game_box["values"] = labels
        self.egame_box["values"] = labels
        self.game_box["state"] = self.egame_box["state"] = "readonly" if labels else "disabled"
        default = next((c for c in (mine.get("game"), old_default, an.cfg.get("default_game")) if c in an.games),
                       None)
        self.game_var.set(self.game_label(default) if default else "")
        self._default_label = self.game_var.get()
        if "extra" in mine:
            self.extra_var.set(mine["extra"])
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
        if not self.an:
            return
        folder = Path(self.folder_var.get().strip('" '))
        if not folder.is_dir():
            messagebox.showerror("Folder", "That folder doesn't exist.")
            return
        if self.refuse_if_busy():
            return
        self.folder = folder
        game = self.code_from_label(self.game_var.get())
        done = wc.read_log(folder, self.an.api, self.cfg["api"])
        sub = self.sub_var.get()
        self.run_bg(lambda: self.an.scan(folder, default_game=game, done_names=done, subfolders=sub),
                    done=self._scanned, msg=f"Scanning {folder} ...")

    def _scanned(self, entries):
        self.entries = entries
        self.current = None
        self.tree.delete(*self.tree.get_children())
        self._iid = {id(e): str(i) for i, e in enumerate(entries)}
        for i, e in enumerate(entries):
            self.tree.insert("", "end", iid=str(i))
            self.update_row(e, sync=False)
        self._sync_status()
        settings = load_settings()
        self.folder_box["values"] = remember_recent(settings, "recent_folders", str(self.folder))
        settings["folder"] = str(self.folder)
        save_settings(settings)
        n_warn = sum(e.worst != "ok" and e.status == "pending" for e in entries)
        self.log(f"Found {len(entries)} images; {n_warn} need a look (yellow/red).")
        self.upload_btn["state"] = "normal" if entries else "disabled"
        self.apply_view()
        shown = self.tree.get_children()
        if shown:
            self.tree.selection_set(shown[0])
            self.tree.see(shown[0])
        else:
            self._show_thumb(None)

    def update_row(self, e, sync=True):
        """Redraw one row; sync=False leaves the counts above the list for the caller to update once."""
        i = self._iid[id(e)]
        if e.status in ("done", "same", "failed"):
            tags = (e.status,)
        else:
            tags = (e.worst,) if e.worst != "ok" else ()
        notes = STATUS_TEXT.get(e.status, "")
        if e.replace and e.status == "pending":
            notes = "replaces wiki file"
        shown = [t for lvl, t in e.notes if lvl != "info" or not notes]
        if e.custom_text is not None and not e.replace and e.status in ("pending", "failed"):
            shown.insert(0, EDITED)
        notes = "; ".join(([notes] if notes else []) + shown)
        name = e.upload_name + ("" if e.upload_name == e.local else f"  (from {e.local})")
        self.tree.item(i, values=("☑" if e.include else "☐", name, e.subject, e.kind or "?",
                                  e.game or "?", notes), tags=tags)
        if sync:
            self._sync_status()

    def update_rows(self):
        for e in self.entries:
            self.update_row(e, sync=False)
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

    def set_include(self, e, val, sync=True):
        if val and e.status in ("done", "same", "uploading"):
            return
        e.include, e.include_locked = val, True
        self.update_row(e, sync)
        if e is self.current:
            self.inc_var.set(val)

    def set_all(self, val):
        """(Un)check the rows on show; with the filter on, hidden rows stay as they are."""
        for i in self.tree.get_children():
            self.set_include(self.entries[int(i)], val, sync=False)
        self._sync_status()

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
        self._show_thumb(e)

    def _show_text(self, e):
        self._loading_detail = True
        self.text.delete("1.0", "end")
        try:
            self.text.insert("1.0", self.an.page_text(e, self.extra_categories()))
        except Exception as ex:  # noqa: BLE001
            self.text.insert("1.0", f"(could not build text: {ex})")
        self.text.edit_modified(False)
        self._loading_detail = False

    def _show_thumb(self, e):
        """Preview the file; for a replacement, the local file next to the wiki's current version.

        Pictures are made in the background (big renders take a moment) and not kept afterwards; a newer
        selection wins over a slower older one.
        """
        self._thumb_token += 1
        token = self._thumb_token
        two = bool(e and e.replace and e.status == "pending")
        (c0, i0, t0), (c1, i1, t1) = self.thumb_cells
        if two:
            c1.pack(side="left", fill="both", expand=True, padx=(4, 0))
        else:
            c1.pack_forget()
        self._thumbs = []
        i0.configure(image="", text="loading..." if e else "(no file selected)")
        i1.configure(image="", text="loading...")
        t0.configure(text="Local file" if two else "")
        t1.configure(text=f"On the wiki now (by {e.wiki_user or '?'})" if two else "")
        if not e:
            return
        f = min(self._scale, 1)          # the preview shrinks with the UI scale but doesn't grow
        size = (round(255 * f), round(205 * f)) if two else (round(520 * f), round(210 * f))
        api, path, name = self.an.api, e.path, e.upload_name

        def shrink(src):
            if isinstance(src, Path) and src.suffix.lower() == ".svg":
                return svg_image(src, size)
            im = Image.open(src)
            im.draft("RGB", size)            # JPEGs decode at a smaller size straight away
            im.thumbnail(size)
            im.load()
            return im

        def work():
            out = []
            try:
                out.append(shrink(path))
            except Exception:  # noqa: BLE001
                out.append(None)
            if two:
                try:
                    w = wc.Wiki(api, retries=0)     # its own session: the main one may be uploading
                    url = w.thumb_url(name, *size)
                    out.append(shrink(io.BytesIO(w.fetch(url))) if url else None)
                except Exception:  # noqa: BLE001
                    out.append(None)
            self.ui(lambda: self._thumbs_ready(token, out))
        threading.Thread(target=work, daemon=True).start()

    def _thumbs_ready(self, token, images):
        if token != self._thumb_token:
            return
        self._thumbs = []
        for n, ((_, lbl, _), im) in enumerate(zip(self.thumb_cells, images)):
            if im is None:
                svg = n == 0 and self.current and self.current.path.suffix.lower() == ".svg" and not fitz
                lbl.configure(image="", text="(no preview: pip install pymupdf for SVG previews)" if svg
                              else "(no preview)")
            else:
                photo = ImageTk.PhotoImage(im)
                self._thumbs.append(photo)
                lbl.configure(image=photo, text="")

    def extra_categories(self):
        return [c.strip().removeprefix("Category:") for c in self.extra_var.get().split(";") if c.strip()]

    def _refresh_text(self):
        if self.current and self.current.custom_text is None:
            self._show_text(self.current)

    def on_text_modified(self, _=None):
        if self.text.edit_modified() and not self._loading_detail and self.current:
            first = self.current.custom_text is None
            self.current.custom_text = self.text.get("1.0", "end-1c").rstrip() + "\n"
            self.text.edit_modified(False)
            if first:                      # the row now shows it's hand-edited
                self.update_row(self.current)

    def reset_text(self):
        if self.current:
            self.current.custom_text = None
            self._show_text(self.current)
            self.update_row(self.current)

    def on_extra(self):
        self._refresh_text()
        if self.an:
            update_settings(**set_wiki_settings(load_settings(), self.an.api, extra=self.extra_var.get()))

    def open_on_wiki(self):
        if self.current and self.an:
            webbrowser.open(self.an.wiki.page_url("File:" + wc.wiki_name(self.current.upload_name)))

    def show_in_explorer(self):
        if self.current and self.current.path.exists():
            subprocess.Popen(f'explorer /select,"{self.current.path}"')

    def on_include(self):
        if self.current:
            self.set_include(self.current, self.inc_var.get())

    def on_kind(self, _=None):
        e = self.current
        if e:
            if self.refuse_if_busy():
                self.show_detail(e)    # the box goes back to what the file has
                return
            for x in self.selected_entries() or [e]:
                x.kind = self.kind_var.get()
                x.kind_locked, x.kind_reason = True, "your choice"
            self.recheck(force=True)   # category may change -> re-check it exists

    def on_game(self, _=None):
        e = self.current
        if e:
            if self.refuse_if_busy():
                self.show_detail(e)
                return
            for x in self.selected_entries() or [e]:
                x.game = self.code_from_label(self.egame_var.get())
                x.game_source, x.game_reason = "you", "your choice"
            self.recheck(force=True)

    def on_default_game(self, _=None):
        """A new 'game if unclear': rows that used the old one pick again. Remembered for this wiki."""
        if self.refuse_if_busy():
            self.game_var.set(self._default_label)
            return
        self._default_label = self.game_var.get()
        code = self.code_from_label(self.game_var.get())
        update_settings(**set_wiki_settings(load_settings(), self.an.api, game=code))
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
        if self.busy:
            if changed:                  # put the boxes back: the change can't be checked now
                self.refuse_if_busy()
                self.upname_var.set(e.upload_name)
                self.subject_var.set(e.subject)
            return
        if subj != e.subject:            # new page -> detect the kind again
            e.kind_locked, e.kind_reason, e.kind = False, "", None
        e.subject, e.upload_name = subj, up
        targets = [x for x in self.selected_entries() if x is not e] + [e] if force else [e]
        self.run_bg(lambda: self.an.analyse(targets), done=lambda _: self._rechecked(targets),
                    msg=f"Checking {subj} ...")

    def _rechecked(self, targets):
        wc.mark_name_clashes(self.entries)   # a rename can make or end a clash with any other row
        self.update_rows()
        self.apply_view()
        if self.current in targets:
            self.show_detail(self.current)

    # ------------------------------------------------------------------ upload

    def upload(self):
        if self.busy:
            messagebox.showinfo("Busy", "Still working on the previous step, one moment.")
            return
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
        cfg, api = self.an.cfg, self.an.api
        summary = self.summary_var.get().strip()
        self.stop.clear()
        self.uploading = True
        self.upload_btn.configure(text="Stop uploading", command=self.stop_upload)

        def work():
            w = self.an.wiki
            if not w.csrf:
                user, pw = wc.load_credentials(self.an.api)
                self.log_threadsafe(f"Logged in to {self.an.site_name} as {w.login(user, pw)}")
            ok = fail = 0
            for n, e in enumerate(todo, 1):
                if self.stop.is_set():
                    break
                e.status = "uploading"
                self.ui(lambda e=e: self.update_row(e))
                try:
                    comment = summary or ((cfg.get("reupload_comment") or cfg["comment"]) if e.replace
                                          else cfg["comment"])
                    good, why = w.upload(e.path, e.upload_name, texts[id(e)], comment, replace=e.replace)
                except Exception as ex:  # noqa: BLE001  (network hiccup: mark failed, keep going)
                    good, why = False, f"{type(ex).__name__}: {ex}"
                try:
                    wc.append_log(folder, good, e.local, why, uploaded_as=e.upload_name, api=api)
                except OSError as ex:      # the upload itself went fine; only the record of it is missing
                    self.log_threadsafe(f"      couldn't write {wc.LOG_NAME}: {ex}", "error")
                if good:
                    ok += 1
                    e.status, e.include, e.logged, e.replace = "done", False, True, False
                    url = w.page_url("File:" + wc.wiki_name(e.upload_name))
                    self.log_threadsafe(f"{'REPL' if why == 'replaced' else 'OK  '}  {e.upload_name}  {url}",
                                        "success")
                else:
                    fail += 1
                    e.status = "failed"
                    e.notes.append(("error", why))
                    self.log_threadsafe(f"FAIL  {e.upload_name}: {why}", "error")
                self.ui(lambda e=e, n=n: (self.update_row(e), self.prog.configure(value=n)))
                if n < len(todo) and not self.stop.is_set():
                    time.sleep(cfg.get("delay_seconds", 1))
            return ok, fail

        def done(res):
            if self._upload_finished():
                return
            ok, fail = res
            left = len(todo) - ok - fail
            stopped = f", stopped with {left} left" if left else ""
            self.log(f"Done: {ok} uploaded, {fail} failed{stopped}.", "error" if fail else "success")
            messagebox.showinfo("Upload", f"{ok} uploaded, {fail} failed{stopped}."
                                + ("\nFailed rows are red; fix and press Upload again to retry." if fail else ""))

        self.run_bg(work, done=done, msg=f"Uploading {len(todo)} files...", on_error=self._upload_finished)

    def _upload_finished(self):
        """The upload ended (finished, stopped, or broke off with an error): the window works normally
        again. Returns True if the window is closing."""
        self.uploading = False
        for e in self.entries:
            if e.status == "uploading":            # it broke off during this file
                e.status = "failed"
        self.upload_btn.configure(text="Upload checked files", command=self.upload,
                                  state="normal" if self.entries else "disabled")
        if self._close_when_done:
            self._quit()
            return True
        wc.mark_name_clashes(self.entries)
        self.update_rows()
        self.apply_view()
        if self.current:
            self.show_detail(self.current)
        return False

    def stop_upload(self):
        """Stop after the file being uploaded now; the rest stay checked for next time."""
        self.stop.set()
        self.upload_btn.configure(text="Stopping...", state="disabled")
        self.log("Stopping after the current file...", "muted")

    def on_close(self):
        if not self.uploading:
            self._quit()
            return
        if messagebox.askyesno("Upload running", "An upload is running. Stop after the current file and "
                                                  "close the window then?"):
            self._close_when_done = True
            self.stop_upload()

    # ------------------------------------------------------------------ list view: sort & filter

    def needs_look(self, e):
        return e.status == "failed" or (e.status == "pending" and e.worst != "ok")

    def sort_by(self, col):
        """Click a heading: sort by it; click it again: the other way round."""
        cur, desc = self._sort
        self._sort = (col, not desc if col == cur else False)
        for c, text in self._headings.items():
            arrow = (" ▼" if self._sort[1] else " ▲") if c == col else ""
            self.tree.heading(c, text=text + arrow)
        self.apply_view()

    def _sort_key(self, e):
        col = self._sort[0]
        rank = {"error": 0, "warn": 1, "ok": 2}
        return {
            "inc": (not e.include,),
            "file": (e.upload_name.lower(),),
            "subject": (e.subject.lower(),),
            "kind": (e.kind or "~",),
            "game": (e.game or "~",),
            "notes": (e.status != "failed", rank[e.worst], e.status, self.tree.set(self._iid[id(e)], "notes")),
        }.get(col, ())

    def apply_view(self):
        """Put the rows in the chosen order and hide the ones the filter leaves out."""
        order = list(range(len(self.entries)))
        if self._sort[0]:
            order.sort(key=lambda i: self._sort_key(self.entries[i]), reverse=self._sort[1])
        only = self.filter_var.get()
        pos = 0
        for i in order:
            e = self.entries[i]
            if only and not self.needs_look(e) and e is not self.current:
                self.tree.detach(str(i))
            else:
                self.tree.move(str(i), "", pos)
                pos += 1

    def on_subfolders(self):
        if self.refuse_if_busy():
            self.sub_var.set(not self.sub_var.get())
            return
        update_settings(subfolders=self.sub_var.get())
        if self.an and self.folder_var.get().strip('" ') and Path(self.folder_var.get().strip('" ')).is_dir():
            self.scan()


if __name__ == "__main__":
    App().mainloop()
