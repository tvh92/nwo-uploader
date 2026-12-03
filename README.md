# Wiki Uploader

Batch-uploads images to a wiki, giving each file its own infobox and categories. Built for the New Wiki
Order wikis (the Ratchet & Clank wiki first), but it works on any MediaWiki site.

## One-time setup
1. Install what it needs: `python -m pip install -r requirements.txt` (Python 3.10 or newer). PyMuPDF
   (`pymupdf`) is optional: without it SVG files get no preview.
1. Create a bot password at `Special:BotPasswords` (see `credentials.example.ini` for the grants).
2. Copy `credentials.example.ini` to `credentials.ini` and fill it in. One `[wiki]` section serves every
   wiki (Fandom accounts are shared); add a section named after a wiki's host for one that needs its own.

## Without Python: `NWO Wiki Uploader.exe`
Double-click `build_exe.bat` once (it needs Python, the requirements and `python -m pip install
pyinstaller`). It builds `NWO Wiki Uploader.exe` into this folder: the GUI as a single file that runs on any
Windows PC without Python. The exe reads `config.yaml` and `credentials.ini` from the folder it sits in and
keeps its settings, logs and title cache there, so keep it beside them (or copy all three to another PC).
It takes a few seconds to start. Build it again after changing the code.

## GUI (`wiki_upload_gui.pyw`)
Double-click `wiki_upload_gui.pyw` (or the exe). Name the **Wiki** (a Fandom name like `ratchetandclank`, a Fandom
address with a language like `ratchetandclank.fandom.com/de`, or any MediaWiki site's address) and press
Enter; recent wikis are in its dropdown. Then pick a folder (recent folders are in its dropdown, and the
last one is scanned again at start). You can also drop a folder on the window, or drop images from one
folder to list only those. Subfolders are skipped unless *Include subfolders* is on; every file
is uploaded under its own name, wherever it sits. *Game if unclear* and *Extra categories* are remembered
per wiki.

What a wiki has decides what goes on the file pages: its games come from `Module:Codename`, and the
description uses `{{infobox file}}` and `{{ref}}` when they exist. A wiki without them gets no game, and
the description goes under a `== Summary ==` heading. Game links are always substituted (the text
`{{subst:Ra}}` would leave), never the template itself.

For every image it:
- takes the subject from the filename (`Darter from RA render 2.png` -> *Darter*);
- takes the **game** from the filename (`from RA` -> *ra*, `from R&C (2016)` -> *rc16*), else from the
  article when its categories name exactly one game ("Enemies in Rift Apart"), else from *Game if
  unclear*. When the article covers several games and none of them is that one, the row turns yellow;
- looks up the subject's article and reads the **kind** from its categories ("Enemies in Rift Apart",
  "Characters in ...") or its infobox, which sets "The"/lowercase and the image category;
- links a plural to its singular page when only that exists (`Darters` -> `All [[darter]]s`,
  `Enemies` -> `All [[Enemy|enemies]]`);
- warns about red links, disambiguation pages, redirects and missing categories, and for red links offers
  the closest existing page names (redirects included) in the *Links to* dropdown. Picking one also
  renames the upload to match. A missing category is only pointed out: create it on the wiki yourself;
- checks what would make the wiki refuse the file: characters a file name can't have (`# < > [ ] | { } :`),
  a file type the wiki doesn't take, a file whose contents aren't what its extension says (a JPEG saved as
  `.png`: red, give it a `.jpg` name under *Upload as*), a file bigger than its upload limit (red), the same image already
  on the wiki under another name (yellow, unchecked), and two files in the batch with the same upload
  name (red).

Yellow rows need a look, red rows can't be uploaded as is. *Only rows that need a look* hides the rest,
and clicking a column heading sorts by it (again: the other way round). Select several rows to set kind
or game for all of them at once. Edit the page text directly if you like: the row then says *✎ page text
edited*, and the text no longer follows kind or game changes (*Reset page text* undoes that). *Open on
wiki* opens the file's page in your browser; *Show in Explorer* shows the file in its folder. *Edit
summary* replaces config's summary for this batch. While a scan, check or upload runs, changes to a row
wait: the window says so and puts the box back.

Press *Upload checked files*; while it runs the button stops the upload after the current file (so does
closing the window). The line above the list says which file is going up and about how long the rest
will take; the window title shows the count too, so you can follow it from the taskbar. Finished files turn
green; the window's log shows each file page's address. A failed upload stays checked and turns yellow,
with the reason in plain words ("last try: the same image is already on the wiki as File:..."): press
*Upload checked files* again to try the failed ones again.

Uploads are logged in `_upload_log.txt` in the folder, with the wiki they went to. Each upload start drops
lines older than 6 hours (`upload_log_hours` in `config.yaml`), so the file stays small. Nothing is lost:
a file already on the wiki is recognised by its contents either way, only it then shows as *already on
wiki* (grey) instead of *uploaded* (green), and a file you uploaded under another name shows as yellow
(*already on the wiki as File:...*, unchecked). Files over 8 MB go up in 4 MB pieces (MediaWiki's chunked upload), so a big render doesn't
time out. Uploads leave the bot's watchlist alone. Lines from before the log
recorded the wiki count for `config.yaml`'s `api`.

If the wiki stumbles (no connection, an error page, too many requests) a call is tried again after 5,
10 and 20 seconds; writes also wait while the wiki's database lags (`maxlag`). If the login runs out
while the window is open, it logs in again by itself. Finding a typed wiki gives each guessed address 8
seconds.

**Watching the folder.** With *Watch folder* on (it is by default), the list follows the folder while the
window is open: new images appear, deleted ones go, and a file saved again (a better render) is checked on
the wiki again, so it shows up as *replaces wiki file*. A file is taken once it has stopped changing, so a
render that is still being written isn't read half-done. A list of dropped images doesn't take in new files.

**Keyboard shortcuts** (also under *Shortcuts* at the top right): Space checks or unchecks the selected
rows, Ctrl+A selects all rows in the list, Ctrl+U uploads, F5 scans the folder again, Ctrl+O picks a
folder, Ctrl+F toggles *Only rows that need a look*, Ctrl+B opens the selected file on the wiki, Ctrl+E
shows it in Explorer, and Ctrl+plus / Ctrl+minus / Ctrl+0 change the UI scale.

**Replacing a file.** Every file is compared with the wiki's file of the same name (by content hash):
- identical: grey, nothing to do;
- different, and the wiki's current version is yours (the bot account, or one listed under
  `own_accounts` in `config.yaml`): checked, *replaces wiki file*. This is the "improved it in
  Blender" case;
- different, uploaded by someone else: yellow and unchecked; check it to replace that file anyway.

The preview of a replacement shows your file next to the wiki's current version.

A replacement uploads a new version of the file with the edit summary `reupload_comment`. The wiki keeps
the file page's text as it is, so the page text shown is not used. If that page has no infobox and no
categories, the row turns yellow, so a bare page isn't kept by mistake. A replacement still stops if the
wiki says the file duplicates some other file.

The list of page titles used for suggestions is cached for a week; *Refresh title list* updates it.

*Dark mode* (top right) switches the whole window at once and is remembered in `_settings.json`; until you
set it, the window follows Windows' app mode. *UI scale* beside it makes all text and controls bigger or
smaller (75–200%), like the Asset Browser's. Window size and divider positions are remembered too.
Everything the log shows is also written to `_logs\<date>.txt` (kept 30 days). The look (colours, layout) matches the NWO Asset Browser;
`theme.py` is a trimmed copy of its `nwo/app/theme.py`.

## Command line (`wiki_upload.py`)
```powershell
python wiki_upload.py prepare "C:\path\to\folder" --wiki ratchetandclank --game ra
python wiki_upload.py upload "C:\path\to\folder" --dry-run
python wiki_upload.py upload "C:\path\to\folder"
```
`prepare` writes `_upload_review.txt` into the folder (lines starting with `#` are notes, never
uploaded). It records the wiki, so `upload` uses the same one, and skips files the wiki already has
exactly (so a rerun resumes). `--game` is the game if unclear.
Replacements are blocks marked `==== name [replace]`. Files the GUI would leave unchecked are left out
as `#=== name` until you change it to `====`: another account's file to replace, an image already on the
wiki under another name, and a file logged as uploaded that's gone from the wiki. `--kind enemy` forces one kind for every file;
`--category "..."` adds an extra category; `--subfolders` takes images in subfolders too (they appear as
`==== sub/name.png` and upload as `name.png`). Without `--game` the wiki's `default_game` is used.

## Config
`config.yaml` holds the kinds (article, lowercase, category) and the rules that map article
categories and infoboxes to kinds. Anything specific to one wiki goes in its section under `wikis:`
(named like `ratchetandclank.fandom.com` or `ratchetandclank.fandom.com/de`): its `default_game`, its
`proper_nouns`, `game_aliases` for names a filename may use for a game, or any other setting to change
there. Code is split into `wikicore.py` (shared logic), `wiki_upload.py` (command line),
`wiki_upload_gui.pyw` (starts the GUI), the `uploader_gui` folder (the GUI itself, one file per part:
see its `__init__.py`) and `theme.py` (GUI colours).

## Tests
`python -m unittest discover tests` runs offline checks of the filename, game, config, page text, log,
review file, retry, upload (chunked, replace, error wording), file type, log tidying and GUI helper logic.
