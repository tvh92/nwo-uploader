"""Keeping the list in step with the folder while the window is open, and folders or images dropped on it.

A background thread lists the folder every few seconds; the window compares that with what it knows.
A new or changed file is only taken once it has stayed the same for one look (a render still being
written keeps changing), then it is checked on the wiki like any other.
"""
import threading
import time
from pathlib import Path
from tkinter import messagebox

import wikicore as wc

from . import dropfiles
from .settings import update_settings

WATCH_SECONDS = 2


def snapshot(folder, subfolders):
    """{path inside the folder: (size, modified time)} for its images."""
    out = {}
    for p in wc.list_images(folder, subfolders):
        st = p.stat()
        out[p.relative_to(folder).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def folder_changes(known, previous, now):
    """(settled new or changed paths, removed paths): a change counts once it looks the same twice running."""
    changed = [r for r, sig in now.items() if known.get(r) != sig and previous.get(r) == sig]
    gone = [r for r in known if r not in now]
    return changed, gone


class WatchMixin:
    def _start_watching(self):
        self._watch_on = self.watch_var.get()
        self._watch_target = None    # (folder, subfolders) of the list on show
        self._known = {}             # what the list holds: {path inside the folder: (size, mtime)}
        self._seen = {}              # the folder at the last look
        threading.Thread(target=self._watch_loop, daemon=True).start()
        # the drop arrives where Tk can't be called: it goes through the queue the window reads (ui)
        if dropfiles.hook(self, lambda paths: self.ui(lambda: self.on_drop(paths))):
            self._drops = True

    def on_watch(self):
        self._watch_on = self.watch_var.get()
        update_settings(watch=self._watch_on)

    def _watch_loop(self):
        while True:
            time.sleep(WATCH_SECONDS)
            target = self._watch_target
            if not target or not self._watch_on:
                continue
            try:
                snap = snapshot(*target)
            except OSError:              # the folder is gone or busy for a moment: look again later
                continue
            self.ui(lambda target=target, snap=snap: self._on_snapshot(target, snap))

    def _watch_reset(self, folder=None, subfolders=False):
        """Start watching what the list now shows (None: nothing)."""
        self._watch_target = (Path(folder), subfolders) if folder else None
        self._known, self._seen = {}, {}
        for e in self.entries:
            try:
                st = e.path.stat()
                self._known[e.local] = (st.st_size, st.st_mtime_ns)
            except OSError:
                pass

    def _on_snapshot(self, target, snap):
        if target != self._watch_target or not self._watch_on or not self.an:
            return
        previous, self._seen = self._seen, snap
        if self.busy:
            return                       # looked at again once the window is free
        changed, gone = folder_changes(self._known, previous, snap)
        if not changed and not gone:
            return
        folder = target[0]
        by_rel = {e.local: e for e in self.entries}
        removed = []
        for r in gone:
            e = by_rel.get(r)
            if e and e.status == "uploading":
                continue
            self._known.pop(r, None)
            if e:
                removed.append(e)
        new_paths, redo = [], []
        for r in changed:
            self._known[r] = snap[r]
            if r in by_rel:
                redo.append(by_rel[r])
            elif self.only is None:      # a list of dropped files doesn't take in new ones
                new_paths.append(folder / r)
        if removed:
            self._remove_rows(removed)
        if not new_paths and not redo:
            if removed:
                self._watched([], [], removed)
            return
        done = wc.read_log(folder, self.an.api, self.cfg["api"])
        new = self.an.make_entries(folder, new_paths, self.code_from_label(self.game_var.get()), done)
        self.run_bg(lambda: self.an.analyse(new + redo), done=lambda _: self._watched(new, redo, removed),
                    quiet=True)

    def _watched(self, new, redo, removed):
        self.entries += new
        self._add_rows(new)
        wc.mark_name_clashes(self.entries)
        self.update_rows()
        self.apply_view()
        if not self.uploading:
            self.upload_btn["state"] = "normal" if self.entries else "disabled"
        parts = []
        for what, items in (("new", new), ("changed", redo), ("removed", removed)):
            if items:
                names = ", ".join(e.local for e in items[:3]) + (", ..." if len(items) > 3 else "")
                parts.append(f"{len(items)} {what} ({names})")
        self.log("Folder changed: " + "; ".join(parts) + ".")
        if self.current in redo:
            self.show_detail(self.current)
        elif self.current is None and new:
            self.tree.selection_set(self._iid[id(new[0])])
            self.tree.see(self._iid[id(new[0])])

    # ---- drops

    def on_drop(self, paths):
        """A folder dropped on the window: scan it. Images from one folder: list only those."""
        if not self.an or self.refuse_if_busy():
            return
        paths = [Path(p) for p in paths]
        folders = [p for p in paths if p.is_dir()]
        if folders:
            if len(folders) > 1:
                self.log(f"Several folders dropped; taking {folders[0]}.", "muted")
            self.folder_var.set(str(folders[0]))
            self.scan()
            return
        images = [p for p in paths if p.suffix.lower() in wc.IMAGE_EXTS and p.is_file()]
        if not images:
            messagebox.showinfo("Drop", "Drop a folder, or image files (" + ", ".join(sorted(wc.IMAGE_EXTS))
                                + ").")
            return
        if len({p.parent for p in images}) > 1:
            messagebox.showinfo("Drop", "Drop images from one folder at a time.")
            return
        self.folder_var.set(str(images[0].parent))
        self.scan(only=images)
