"""The selected file's fields (upload name, link, kind, game), its notes and its page text."""
import subprocess
import webbrowser

import wikicore as wc

from .settings import load_settings, set_wiki_settings, update_settings


class DetailMixin:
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
