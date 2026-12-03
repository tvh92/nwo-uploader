"""Uploading the checked files, with progress and an estimate of the time left."""
import time
from tkinter import messagebox

import wikicore as wc

from .filelist import LAST_TRY


def time_left_text(seconds):
    """'about 40 s', 'about 3 min', 'about 1 h 20 min'."""
    s = max(0, round(seconds))
    if s < 60:
        return f"about {max(5, round(s / 5) * 5)} s"
    m = round(s / 60)
    return f"about {m} min" if m < 60 else f"about {m // 60} h {m % 60:02d} min"


def progress_text(n, total, elapsed):
    """The status line while file n of total is going up, elapsed seconds after the first one started."""
    text = f"Uploading {n} of {total}"
    finished = n - 1
    if finished:                 # files take about as long as the ones before (delay included)
        text += f", {time_left_text(elapsed / finished * (total - finished))} left"
    return text + "..."


class UploadMixin:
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
        retry = sum(e.status == "failed" for e in todo)
        msg = f"Upload {len(todo)} files to {self.an.site_name}?"
        if retry:
            msg += f"\n\n{retry} of them failed before and are tried again."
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
        try:
            gone = wc.prune_log(folder, cfg.get("upload_log_hours", 6))
            if gone:
                self.log(f"Tidied {wc.LOG_NAME}: dropped {gone} lines older than "
                         f"{cfg.get('upload_log_hours', 6)} hours.", "muted")
        except OSError as ex:
            self.log(f"Couldn't tidy {wc.LOG_NAME}: {ex}", "error")

        def work():
            w = self.an.wiki
            if not w.csrf:
                user, pw = wc.load_credentials(self.an.api)
                self.log_threadsafe(f"Logged in to {self.an.site_name} as {w.login(user, pw)}")
            ok = fail = 0
            start = time.monotonic()
            for n, e in enumerate(todo, 1):
                if self.stop.is_set():
                    break
                e.status = "uploading"
                e.notes = [x for x in e.notes if not x[1].startswith(LAST_TRY)]
                text = progress_text(n, len(todo), time.monotonic() - start)
                self.ui(lambda e=e, text=text, n=n: (self.update_row(e), self._upload_progress(text, n - 1,
                                                                                                len(todo))))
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
                else:                      # stays checked: the Upload button tries it again
                    fail += 1
                    e.status = "failed"
                    e.notes.append(("warn", LAST_TRY + why))
                    self.log_threadsafe(f"FAIL  {e.upload_name}: {why}", "error")
                self.ui(lambda e=e, n=n: (self.update_row(e), self.prog.configure(value=n)))
                if n < len(todo) and not self.stop.is_set():
                    time.sleep(cfg.get("delay_seconds", 1))
            return ok, fail, time.monotonic() - start

        def done(res):
            if self._upload_finished():
                return
            ok, fail, took = res
            left = len(todo) - ok - fail
            stopped = f", stopped with {left} left" if left else ""
            took = f" in {round(took / 60)} min" if took >= 90 else ""
            self.log(f"Done{took}: {ok} uploaded, {fail} failed{stopped}.", "error" if fail else "success")
            messagebox.showinfo("Upload", f"{ok} uploaded, {fail} failed{stopped}."
                                + ("\nFailed files are yellow and still checked: press Upload again to try "
                                   "them again." if fail else ""))

        self.run_bg(work, done=done, msg=f"Uploading {len(todo)} files...", on_error=self._upload_finished)

    def _upload_progress(self, text, finished, total):
        """The status line and the window title (seen in the taskbar) while uploading."""
        if self.stop.is_set():
            return
        self.busy_msg = text
        self._sync_status()
        self.title(f"{finished}/{total} uploaded - NWO Wiki Uploader - {self.an.site_name}")

    def _upload_finished(self):
        """The upload ended (finished, stopped, or broke off with an error): the window works normally
        again. Returns True if the window is closing."""
        self.uploading = False
        self.title(f"NWO Wiki Uploader - {self.an.site_name}")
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
        self.busy_msg = "Stopping after the current file..."
        self._sync_status()
        self.upload_btn.configure(text="Stopping...", state="disabled")
        self.log("Stopping after the current file...", "muted")
