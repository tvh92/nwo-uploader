"""The preview above the selected file's fields: the file, and for a replacement the wiki's version beside it."""
import io
import threading
from pathlib import Path

from PIL import Image, ImageTk

import wikicore as wc

try:                                  # optional: renders SVG previews (pip install pymupdf)
    import pymupdf as fitz
except ImportError:
    fitz = None


def svg_image(path, size):
    """An SVG drawn to fit size (PyMuPDF), or None when PyMuPDF isn't installed."""
    if not fitz:
        return None
    with fitz.open(path) as doc:
        page = doc[0]
        zoom = min(size[0] / max(page.rect.width, 1), size[1] / max(page.rect.height, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=True)
        return Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)


def shrink(src, size):
    """A picture of src (a path or bytes) at most size big."""
    if isinstance(src, Path) and src.suffix.lower() == ".svg":
        return svg_image(src, size)
    im = Image.open(src)
    im.draft("RGB", size)            # JPEGs decode at a smaller size straight away
    im.thumbnail(size)
    im.load()
    return im


class PreviewMixin:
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

        def work():
            out = []
            try:
                out.append(shrink(path, size))
            except Exception:  # noqa: BLE001
                out.append(None)
            if two:
                try:
                    w = wc.Wiki(api, retries=0)     # its own session: the main one may be uploading
                    url = w.thumb_url(name, *size)
                    out.append(shrink(io.BytesIO(w.fetch(url)), size) if url else None)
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
