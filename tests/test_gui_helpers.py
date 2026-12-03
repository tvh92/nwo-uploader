"""Offline tests for the GUI's helpers that don't need a window. Run:  python -m unittest discover tests"""
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from uploader_gui import preview, settings, upload, watch  # noqa: E402

gui = types.SimpleNamespace(**vars(settings), **{k: getattr(preview, k) for k in ("fitz", "svg_image")})


class SettingsTests(unittest.TestCase):
    def test_remember_recent(self):
        s = {"recent_folders": ["b", "a", "c"]}
        self.assertEqual(gui.remember_recent(s, "recent_folders", "a"), ["a", "b", "c"])
        for i in range(20):
            gui.remember_recent(s, "recent_folders", str(i))
        self.assertEqual(len(s["recent_folders"]), gui.RECENT)
        self.assertEqual(s["recent_folders"][0], "19")

    def test_per_wiki(self):
        s = {}
        gui.set_wiki_settings(s, "https://en/api.php", game="ra")
        gui.set_wiki_settings(s, "https://en/api.php", extra="Cat A")
        gui.set_wiki_settings(s, "https://de/api.php", game="rc16")
        self.assertEqual(gui.wiki_settings(s, "https://en/api.php"), {"game": "ra", "extra": "Cat A"})
        self.assertEqual(gui.wiki_settings(s, "https://de/api.php"), {"game": "rc16"})
        self.assertEqual(gui.wiki_settings(s, "https://other/api.php"), {})

    def test_prune_logs(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / "2020-01-01.txt", Path(d) / "today.txt"
            old.write_text("x")
            new.write_text("y")
            past = time.time() - 40 * 86400
            os.utime(old, (past, past))
            gui.prune_logs(d)
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["today.txt"])
        gui.prune_logs(Path(d) / "missing")      # no folder: nothing to do


class UploadProgressTests(unittest.TestCase):
    def test_time_left(self):
        self.assertEqual(upload.time_left_text(12), "about 10 s")
        self.assertEqual(upload.time_left_text(185), "about 3 min")
        self.assertEqual(upload.time_left_text(4800), "about 1 h 20 min")
        self.assertEqual(upload.progress_text(1, 80, 0), "Uploading 1 of 80...")
        self.assertEqual(upload.progress_text(11, 80, 100), "Uploading 11 of 80, about 12 min left...")


class WatchTests(unittest.TestCase):
    def test_folder_changes_wait_until_settled(self):
        known = {"a.png": (1, 1), "b.png": (1, 1)}
        # c.png is new but still being written; a.png changed and stayed that way; b.png was removed
        changed, gone = watch.folder_changes(known, {"a.png": (2, 2), "c.png": (5, 5)},
                                             {"a.png": (2, 2), "c.png": (9, 9)})
        self.assertEqual((changed, gone), (["a.png"], ["b.png"]))


@unittest.skipUnless(gui.fitz, "PyMuPDF not installed")
class SvgTests(unittest.TestCase):
    def test_svg_preview(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.svg"
            p.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
                         '<rect width="100" height="50" fill="red"/></svg>')
            im = gui.svg_image(p, (200, 200))
        self.assertEqual(im.size, (200, 100))


if __name__ == "__main__":
    unittest.main()
