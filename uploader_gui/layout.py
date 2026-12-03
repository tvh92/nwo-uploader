"""Building the window's widgets, and switching theme and UI scale.

Looks like the NWO Asset Browser: same light/dark palettes (theme.py) and the same layout of a Sources box,
an action row with the accent button, the list | details split, and the log underneath.
"""
import tkinter as tk
from tkinter import ttk

import theme

from .settings import load_settings, save_settings, update_settings

# File list columns: (id, heading, width at 100% UI scale, stretches)
COLUMNS = [("inc", "Up", 36, False), ("file", "File", 240, True), ("subject", "Links to", 150, True),
           ("kind", "Kind", 80, False), ("game", "Game", 50, False), ("notes", "Notes", 320, True)]
THUMB_HEIGHT = 230

SHORTCUTS = """Keyboard shortcuts
Space\tcheck / uncheck the selected rows
Ctrl+A\tselect every row on show (in the list)
Ctrl+U\tupload checked files
F5\tscan the folder again
Ctrl+O\tchoose a folder
Ctrl+F\tonly rows that need a look, on / off
Ctrl+B\topen the selected file on the wiki
Ctrl+E\tshow the selected file in Explorer
Ctrl+ +  /  Ctrl+ -  /  Ctrl+0\tUI scale bigger / smaller / 100%

You can also drop a folder, or images from one folder, on the window."""

HELP = {
    "wiki": "The wiki to upload to: a Fandom name (ratchetandclank), a Fandom address with a language\n"
            "(ratchetandclank.fandom.com/de), or any MediaWiki site's address. Press Enter or Connect.",
    "folder": "The folder with the images to upload (Ctrl+O). Subfolders are skipped unless 'Include subfolders'\n"
              "is on. You can also drop a folder on the window, or images from one folder to list only those.",
    "subfolders": "Also take the images in subfolders (and their subfolders). Each is uploaded under its own\n"
                  "file name, so two files of the same name in different folders clash (red).",
    "watch": "While the window is open, new, changed and removed images in the folder show up in the list\n"
             "by themselves (checked every 2 seconds). A changed file is checked on the wiki again.",
    "summary": "The edit summary for every upload. Leave it empty for config.yaml's: 'comment' for new files,\n"
               "'reupload_comment' for replacements.",
    "filter": "Show only rows that need a look: yellow or red ones that aren't uploaded yet, and failed ones (Ctrl+F).",
    "game": "The game comes from the filename (\"... from RA render.png\"), else from the article's\n"
            "categories when they name one game. This one is used when neither settles it.",
    "extra": "Added to every file's page, separated by ';'. \"Category:\" is optional.",
    "titles": "The page titles used for 'Links to' suggestions are cached for a week. This fetches them again.",
    "dark": "Dark or light colours for the whole window. Applies at once and is remembered.",
    "scale": "Make all text and controls bigger or smaller (Ctrl+plus / Ctrl+minus). Applies at once and is\n"
             "remembered.",
    "open": "Open this file's page on the wiki in your browser (Ctrl+B).",
    "explorer": "Show this file in Windows Explorer (Ctrl+E).",
    "scan": "Read the folder again and check every image on the wiki (F5).",
    "upload": "Upload every checked file that isn't uploaded yet (Ctrl+U). A checked file whose name is already\n"
              "on the wiki replaces that file (only when it differs); the wiki keeps its page text.\n"
              "A file that fails stays checked (yellow): press this again to try it again.\n"
              "While uploading this button stops the upload after the current file.",
}


class LayoutMixin:
    def _tip(self, text, *widgets):
        for w in widgets:
            theme.Tooltip(tk, w, text)

    def _build(self):
        settings = load_settings()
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
        self.sub_var = tk.BooleanVar(value=bool(settings.get("subfolders")))
        sub_box = ttk.Checkbutton(option_row, text="Include subfolders  ⓘ", variable=self.sub_var,
                                  command=self.on_subfolders)
        sub_box.pack(side="left", padx=(0, 16))
        self._tip(HELP["subfolders"], sub_box)
        self.watch_var = tk.BooleanVar(value=settings.get("watch", True))
        watch_box = ttk.Checkbutton(option_row, text="Watch folder  ⓘ", variable=self.watch_var,
                                    command=self.on_watch)
        watch_box.pack(side="left", padx=(0, 16))
        self._tip(HELP["watch"], watch_box)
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
        keys_lbl = ttk.Label(option_row, text="Shortcuts  ⓘ", style="Muted.TLabel")
        keys_lbl.pack(side="right", padx=(0, 18))
        self._tip(SHORTCUTS, keys_lbl)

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
        self.tree.bind("<Control-a>", lambda e: self.select_all_rows())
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
        """Row and log-line colours; tags aren't widget options, so each theme switch sets them again.
        A failed upload is yellow like a warning: it stays checked for the next try."""
        c = theme.color
        self.tree.tag_configure("warn", background=c("row_warn"), foreground=c("fg"))
        self.tree.tag_configure("failed", background=c("row_warn"), foreground=c("fg"))
        self.tree.tag_configure("error", background=c("row_error"), foreground=c("fg"))
        self.tree.tag_configure("done", background=c("row_done"), foreground=c("ok"))
        self.tree.tag_configure("same", foreground=c("muted"))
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

    def step_ui_scale(self, step):
        """One UI scale up (+1) or down (-1); 0 goes back to 100%."""
        scales = list(theme.UI_SCALES)
        cur = scales.index(self.ui_scale_var.get()) if self.ui_scale_var.get() in scales else scales.index("100%")
        new = scales.index("100%") if step == 0 else max(0, min(len(scales) - 1, cur + step))
        if scales[new] != self.ui_scale_var.get():
            self.ui_scale_var.set(scales[new])
            self.on_ui_scale()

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
