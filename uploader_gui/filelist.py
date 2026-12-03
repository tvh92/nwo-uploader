"""The file list: one row per image, its check box, sorting by a column and the 'need a look' filter.

Rows are keyed by an id of their own (not their place in the list), so rows can come and go while the
window is open (a watched folder changes).
"""
STATUS_TEXT = {"pending": "", "done": "uploaded", "failed": "upload failed", "same": "already on wiki",
               "uploading": "uploading..."}
EDITED = "✎ page text edited"
LAST_TRY = "last try: "           # the note a failed upload leaves: why the wiki refused it


class FileListMixin:
    # ---- rows coming and going

    def _clear_rows(self):
        """Empty the list, hidden (filtered) rows included."""
        if self._by_iid:
            self.tree.delete(*self._by_iid)
        self._iid, self._by_iid = {}, {}

    def _add_rows(self, entries):
        """Rows for entries that are already in self.entries; the caller updates counts and view."""
        for e in entries:
            self._next_iid += 1
            iid = str(self._next_iid)
            self._iid[id(e)], self._by_iid[iid] = iid, e
            self.tree.insert("", "end", iid=iid)
            self.update_row(e, sync=False)

    def _remove_rows(self, entries):
        for e in entries:
            iid = self._iid.pop(id(e), None)
            if iid:
                self._by_iid.pop(iid, None)
                self.tree.delete(iid)
            if e in self.entries:
                self.entries.remove(e)
            if e is self.current:
                self.current = None
                self.notes_lbl["text"] = ""
                self._show_thumb(None)

    def update_row(self, e, sync=True):
        """Redraw one row; sync=False leaves the counts above the list for the caller to update once."""
        i = self._iid.get(id(e))
        if not i:
            return
        if e.status in ("done", "same", "failed"):
            tags = (e.status,)
        else:
            tags = (e.worst,) if e.worst != "ok" else ()
        if e.status == "failed" and e.worst == "error":
            tags = ("error",)         # it can't go up as it is: red, like any other row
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

    # ---- selection and check boxes

    def selected_entries(self):
        return [self._by_iid[i] for i in self.tree.selection() if i in self._by_iid]

    def select_all_rows(self):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def on_tree_click(self, ev):
        if self.tree.identify_column(ev.x) == "#1" and self.tree.identify_region(ev.x, ev.y) == "cell":
            e = self._by_iid.get(self.tree.identify_row(ev.y))
            if e:
                self.set_include(e, not e.include)
                return "break"

    def toggle_selected(self):
        sel = self.selected_entries()
        if sel:
            val = not sel[0].include
            for e in sel:
                self.set_include(e, val, sync=False)
            self._sync_status()
        return "break"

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
            self.set_include(self._by_iid[i], val, sync=False)
        self._sync_status()

    def on_select(self, _=None):
        sel = self.selected_entries()
        if sel:
            self.show_detail(sel[0])

    # ---- sort & filter

    def needs_look(self, e):
        return e.status == "failed" or (e.status == "pending" and e.worst != "ok")

    def toggle_filter(self):
        self.filter_var.set(not self.filter_var.get())
        self.apply_view()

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
        order = list(self.entries)
        if self._sort[0]:
            order.sort(key=self._sort_key, reverse=self._sort[1])
        only = self.filter_var.get()
        pos = 0
        for e in order:
            iid = self._iid[id(e)]
            if only and not self.needs_look(e) and e is not self.current:
                self.tree.detach(iid)
            else:
                self.tree.move(iid, "", pos)
                pos += 1
