"""The uploader's window: background work, the log, connecting to a wiki, scanning, shortcuts and closing.

The rest of the window's behaviour is in the mixins next to this file (see __init__.py).
"""
import queue
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

import theme
import wikicore as wc

from .detail import DetailMixin
from .filelist import FileListMixin
from .layout import LayoutMixin
from .preview import PreviewMixin
from .settings import (LOG_DIR, load_settings, prune_logs, remember_recent, save_settings, update_settings,
                       wiki_settings)
from .upload import UploadMixin
from .watch import WatchMixin


class App(LayoutMixin, FileListMixin, DetailMixin, PreviewMixin, UploadMixin, WatchMixin, tk.Tk):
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
        self.only = None             # the dropped files the list is limited to (paths), or None: all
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
        self._iid, self._by_iid = {}, {}   # id(entry) -> its row's iid, and back to the entry
        self._next_iid = 0
        self._default_label = ""     # 'Game if unclear' as last applied (to undo a refused change)
        self._drops = False          # files can be dropped on the window

        self._build()
        self._apply_scale_to_widgets()
        self._bind_keys()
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
        self._start_watching()
        self.log("--- window opened", "muted")
        self.connect()

    def _bind_keys(self):
        """Window-wide shortcuts (the list's own, Space and Ctrl+A, are bound in layout). The page text box
        gets them too, so its own Ctrl+letter keys (emacs-style moves) don't also fire."""
        keys = {"<Control-u>": self.upload, "<F5>": self.scan, "<Control-o>": self.browse,
                "<Control-f>": self.toggle_filter, "<Control-b>": self.open_on_wiki,
                "<Control-e>": self.show_in_explorer, "<Control-plus>": lambda: self.step_ui_scale(1),
                "<Control-equal>": lambda: self.step_ui_scale(1), "<Control-minus>": lambda: self.step_ui_scale(-1),
                "<Control-0>": lambda: self.step_ui_scale(0)}
        for seq, fn in keys.items():
            def run(_e, fn=fn):
                fn()
                return "break"
            self.bind(seq, run)
            self.text.bind(seq, run)
            if seq.startswith("<Control-") and len(seq[9:-1]) == 1 and seq[9].isalpha():   # with Caps Lock on
                upper = seq[:9] + seq[9:-1].upper() + ">"
                self.bind(upper, run)
                self.text.bind(upper, run)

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

    def run_bg(self, fn, done=None, msg=None, on_error=None, quiet=False):
        """Run fn in the background; then done(result) here, or on_error() if it raised (after the error
        is shown; quiet: only in the log), so whatever the step changed in the window can be put back."""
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
                self.q.put(("error", ex, traceback.format_exc(), on_error, quiet))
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
                elif kind in ("done", "error"):
                    self.busy = False
                    self.busy_msg = ""
                    self.config(cursor="")
                    self._sync_status()
                    if kind == "done":
                        if item[1]:
                            item[1](item[2])
                        continue
                    self.log(item[2], "error")
                    if item[3]:
                        item[3]()
                    if not item[4]:
                        messagebox.showerror("Error", str(item[1]))
        except queue.Empty:
            pass
        except tk.TclError:          # the window is gone
            return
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
        failed = sum(e.status == "failed" for e in self.entries)
        done = len(self.entries) - len(todo)
        parts = [f"{len(self.entries)} {'dropped ' if self.only else ''}images", f"{checked} checked"]
        if look:
            parts.append(f"{look} need a look")
        if failed:
            parts.append(f"{failed} failed")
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
        self._clear_rows()
        self.entries, self.current = [], None
        self._watch_reset()
        self._sync_status()
        self.log(f"Ready: {an.site_name}, {len(an.games)} games, {len(an.titles)} page titles.", "success")
        if self.folder_var.get().strip() and Path(self.folder_var.get().strip('" ')).is_dir():
            self.scan(only=self.only)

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

    def scan(self, only=None):
        """Read the folder and check its images on the wiki; only: just these files of it (dropped ones)."""
        if not self.an:
            return
        folder = Path(self.folder_var.get().strip('" '))
        if not folder.is_dir():
            messagebox.showerror("Folder", "That folder doesn't exist.")
            return
        if self.refuse_if_busy():
            return
        self.folder = folder
        self.only = [p for p in only if p.exists()] if only else None
        game = self.code_from_label(self.game_var.get())
        done = wc.read_log(folder, self.an.api, self.cfg["api"])
        sub = self.sub_var.get() and not self.only
        files = self.only
        what = f"{len(files)} dropped files in {folder}" if files else str(folder)
        self.run_bg(lambda: self.an.scan(folder, default_game=game, done_names=done, subfolders=sub, files=files),
                    done=lambda entries: self._scanned(entries, sub), msg=f"Scanning {what} ...")

    def _scanned(self, entries, subfolders=False):
        self._clear_rows()
        self.entries = entries
        self.current = None
        self._add_rows(entries)
        self._watch_reset(self.folder, subfolders)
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

    def on_subfolders(self):
        if self.refuse_if_busy():
            self.sub_var.set(not self.sub_var.get())
            return
        update_settings(subfolders=self.sub_var.get())
        if self.an and self.folder_var.get().strip('" ') and Path(self.folder_var.get().strip('" ')).is_dir():
            self.scan()

    # ------------------------------------------------------------------ closing

    def on_close(self):
        if not self.uploading:
            self._quit()
            return
        if messagebox.askyesno("Upload running", "An upload is running. Stop after the current file and "
                                                  "close the window then?"):
            self._close_when_done = True
            self.stop_upload()


def main():
    App().mainloop()
