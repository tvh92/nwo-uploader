# Wiki Uploader

Batch-uploads images to a wiki, giving each file its own infobox and categories. Built for the New Wiki
Order wikis (the Ratchet & Clank wiki first), but it works on any MediaWiki site.

## One-time setup
1. Create a bot password at `Special:BotPasswords` (see `credentials.example.ini` for the grants).
2. Copy `credentials.example.ini` to `credentials.ini` and fill it in. One `[wiki]` section serves every
   wiki (Fandom accounts are shared); add a section named after a wiki's host for one that needs its own.

## GUI (`wiki_upload_gui.pyw`)
Double-click `wiki_upload_gui.pyw`. Name the **Wiki** (a Fandom name like `ratchetandclank`, a Fandom
address with a language like `ratchetandclank.fandom.com/de`, or any MediaWiki site's address) and press
Enter; recent wikis are in its dropdown. Then pick a folder (subfolders are ignored).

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
- warns about red links, disambiguation pages, redirects and missing categories, and for red links offers the closest existing page names (redirects included) in the
  *Links to* dropdown. Picking one also renames the upload to match.

Yellow rows need a look, red rows can't be uploaded as is. Select several rows to set kind or game for
all of them at once. Edit the page text directly if you like (*Reset page text* undoes that).
Press *Upload checked files*; finished files turn green and are logged in `_upload_log.txt` in the
folder, so they are skipped next time.

**Replacing a file.** Every file is compared with the wiki's file of the same name (by content hash):
- identical: grey, nothing to do;
- different, and the wiki's current version is yours (the bot account, or one listed under
  `own_accounts` in `config.yaml`): checked, *replaces wiki file*. This is the "improved it in
  Blender" case;
- different, uploaded by someone else: yellow and unchecked; check it to replace that file anyway.

A replacement uploads a new version of the file with the edit summary `reupload_comment`. The wiki keeps
the file page's text as it is, so the page text shown is not used. A replacement still stops if the
wiki says the file duplicates some other file.

The list of page titles used for suggestions is cached for a week; *Refresh title list* updates it.

*Dark mode* (top right) switches the whole window at once and is remembered in `_settings.json`; until you
set it, the window follows Windows' app mode. The look (colours, layout) matches the NWO Asset Browser;
`theme.py` is a trimmed copy of its `nwo/app/theme.py`.

## Command line (`wiki_upload.py`)
```powershell
python wiki_upload.py prepare "C:\path\to\folder" --wiki ratchetandclank --game ra
python wiki_upload.py upload "C:\path\to\folder" --dry-run
python wiki_upload.py upload "C:\path\to\folder"
```
`prepare` writes `_upload_review.txt` into the folder (lines starting with `#` are notes, never
uploaded). It records the wiki, so `upload` uses the same one. `--game` is the game if unclear.
Replacements are blocks marked `==== name [replace]`; another account's file is left out as
`#=== name [replace]` until you change it to `====`. `--kind enemy` forces one kind for every file; `--category "..."` adds an extra category.

## Config
`config.yaml` holds the kinds (article, lowercase, category) and the rules that map article
categories and infoboxes to kinds. Code is split into `wikicore.py` (shared logic),
`wiki_upload.py` (command line), `wiki_upload_gui.pyw` (GUI) and `theme.py` (GUI colours).
