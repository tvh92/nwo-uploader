"""Batch file uploader for the Ratchet & Clank Fandom wiki (command line).

For the GUI, run wiki_upload_gui.pyw instead. Two steps here:
  1. prepare  - scans a folder, writes one review file with a complete file page
                (infobox + categories) per image, plus warnings from wiki checks.
                The kind (enemy, character...) is read from each subject's article.
  2. upload   - uploads every file in the review file with exactly the text you
                reviewed. Finished uploads are logged, so a rerun resumes. A block
                marked [replace] uploads a new version of the wiki's file instead
                (the wiki keeps that file's page text).

See README.md for usage.
"""
import argparse
import sys
import time
from pathlib import Path

import wikicore as wc

REVIEW_NAME = "_upload_review.txt"
REPLACE_MARK = "[replace]"

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def cmd_prepare(args):
    cfg = wc.load_config()
    folder = Path(args.folder)
    review = folder / REVIEW_NAME
    if review.exists() and not args.force:
        sys.exit(f"{review} already exists. Use --force to overwrite it (your edits would be lost).")

    api = cfg["api"]
    if args.wiki:
        try:
            api, _ = wc.find_wiki(args.wiki)
        except wc.WikiError as ex:
            sys.exit(str(ex))
    an = wc.Analyzer(cfg, api=api)
    if args.kind and args.kind not in an.cfg["kinds"]:
        sys.exit(f"Unknown kind '{args.kind}'. Known: {', '.join(an.cfg['kinds'])}")
    an.load()
    game = args.game or an.cfg.get("default_game") or None
    if game and game not in an.games:
        if args.game:
            sys.exit(f"Unknown game code '{args.game}'. Known: {', '.join(an.games)}")
        game = None                      # config's default_game isn't on this wiki
    entries = an.scan(folder, default_game=game, done_names=wc.read_log(folder, an.api, cfg["api"]),
                      subfolders=args.subfolders)
    if not entries:
        sys.exit("No image files found.")
    if args.kind:
        for e in entries:
            e.kind, e.kind_locked, e.kind_reason = args.kind, True, "--kind"
        an.analyse(entries)
        wc.mark_name_clashes(entries)

    lines, warn_count = review_lines(an, entries, game, args.kind, args.category or [])
    review.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {review} ({len(entries)} files, {warn_count} warnings)")


def review_lines(an, entries, game=None, kind=None, categories=()):
    """The review file's lines for a scanned batch, and how many warnings they carry.

    A file the GUI would leave unchecked (the same image is already on the wiki under another name, it's
    logged as uploaded but gone from the wiki, someone else's file it would replace) is written as a
    '#===' block: left out until you make it '===='."""
    lines = [
        f"# Wiki: {an.api}  ({an.site_name})",
        f"# Batch: game if unclear={game or '(none)'}  kind={kind or '(from articles)'}",
        "# Edit freely. Each file starts at a '==== filename' line; everything until the next",
        "# '====' line is uploaded as that file's page. Lines starting with '#' are notes and",
        "# are never uploaded. Delete a whole block to skip that file. A file in a subfolder is",
        "# named with its folder ('sub/x.png') and uploaded under its own name ('x.png').",
        f"# '==== name {REPLACE_MARK}' uploads a new version of the wiki's file of that name; the wiki",
        "# keeps that file's page text. A '#=== name' line is a file left out: make it '====' to add it.",
        "",
    ]
    warn_count = 0
    for e in entries:
        if e.status in ("done", "same"):
            continue
        mark = f" {REPLACE_MARK}" if e.replace else ""
        lines.append(f"{'====' if e.include else '#==='} {e.local}{mark}")
        if e.game_reason and e.game:
            lines.append(f"# game: {e.game} (from {e.game_reason})")
        if e.kind_reason and e.kind_reason != "--kind":
            lines.append(f"# kind: {e.kind} (from {e.kind_reason})")
        for lvl, text in e.notes:
            lines.append(f"# {'WARNING: ' if lvl != 'info' else 'note: '}{text}")
            warn_count += lvl != "info"
        if not e.replace:            # a replacement's page text is never used
            lines.append(an.page_text(e, categories))
    return lines, warn_count


def parse_review(path):
    """(wiki api or None, [(file name, page text, replace)])."""
    blocks, cur, api = [], None, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# Wiki: "):
            api = line[8:].split()[0]
        elif line.startswith("==== "):
            name = line[5:].strip()
            replace = name.endswith(REPLACE_MARK)
            cur = [name.removesuffix(REPLACE_MARK).strip(), [], replace]
            blocks.append(cur)
        elif line.startswith("#==="):
            cur = None
        elif cur and not line.startswith("#"):
            cur[1].append(line)
    return api, [(name, "\n".join(body).strip() + "\n", repl) for name, body, repl in blocks]


def cmd_upload(args):
    cfg = wc.load_config()
    folder = Path(args.folder)
    review = folder / REVIEW_NAME
    if not review.exists():
        sys.exit(f"No {REVIEW_NAME} in that folder. Run 'prepare' first.")
    api, entries = parse_review(review)
    api = api or cfg["api"]
    done = wc.read_log(folder, api, cfg["api"])
    wiki = wc.Wiki(api)
    on_wiki = wiki.file_info([Path(n).name for n, _, _ in entries])

    def identical(n):
        """The wiki's file of this name is this very file (so it's uploaded, logged or not)."""
        sha = (on_wiki.get(Path(n).name) or {}).get("sha1")
        return bool(sha) and (folder / n).exists() and sha == wc.file_sha1(folder / n)
    todo = []
    for n, t, r in entries:
        if r:      # replace only while it still differs from the wiki's copy
            if (folder / n).exists() and not identical(n):
                todo.append((n, t, r))
        elif n not in done and not identical(n):
            todo.append((n, t, r))
    missing = [n for n, _, _ in todo if not (folder / n).exists()]
    if missing:
        sys.exit("These files are in the review file but not in the folder:\n  " + "\n  ".join(missing))
    print(f"{api}: {len(entries)} in review file, {len(entries) - len(todo)} already uploaded, {len(todo)} to go"
          f" ({sum(r for _, _, r in todo)} of them replace a wiki file)")

    if args.dry_run:
        for n, t, r in todo:
            print(f"\n---- {n}" + ("  (replaces the wiki's file; its page text is kept)" if r else f"\n{t}"))
        return

    try:
        user, pw = wc.load_credentials(api)
        print(f"Logged in as {wiki.login(user, pw)}")
        wiki.site_info()                 # for the file pages' addresses printed below
    except wc.WikiError as ex:
        sys.exit(str(ex))

    wcfg = wc.config_for(cfg, api)
    try:
        wc.prune_log(folder, wcfg.get("upload_log_hours", 6))
    except OSError as ex:
        print(f"      (couldn't tidy {wc.LOG_NAME}: {ex})")
    ok = fail = 0
    for i, (n, text, repl) in enumerate(todo, 1):
        comment = args.comment or (wcfg.get("reupload_comment") if repl else None) or wcfg["comment"]
        name = Path(n).name
        try:
            good, why = wiki.upload(folder / n, name, text, comment, replace=repl)
        except Exception as ex:  # noqa: BLE001  (network trouble after retries: note it, go on)
            good, why = False, f"{type(ex).__name__}: {ex}"
        try:
            wc.append_log(folder, good, n, why, uploaded_as=name, api=api)
        except OSError as ex:
            print(f"      (couldn't write {wc.LOG_NAME}: {ex})")
        ok += good
        fail += not good
        print(f"{'REPL' if why == 'replaced' else 'OK  '}  {n}  {wiki.page_url('File:' + wc.wiki_name(name))}"
              if good else f"FAIL  {n}: {why}")
        if i < len(todo):
            time.sleep(wcfg.get("delay_seconds", 1))
    print(f"\nDone: {ok} uploaded, {fail} failed. Rerun 'upload' to retry failures.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="write the review file for a folder")
    p.add_argument("folder")
    p.add_argument("--wiki", help="wiki to upload to: a Fandom name (ratchetandclank), a Fandom address "
                                  "(with language: x.fandom.com/de) or any MediaWiki address; default from config")
    p.add_argument("--game", help="game if unclear (Module:Codename code, e.g. rc16, ra; default: the wiki's "
                                  "default_game in config.yaml); 'from RA' in a filename or an article "
                                  "categorised for one game wins over it")
    p.add_argument("--kind", help="force one kind for all files (default: read from each article)")
    p.add_argument("--category", action="append", help="extra category (repeatable), without 'Category:'")
    p.add_argument("--subfolders", action="store_true", help="also take images in subfolders")
    p.add_argument("--force", action="store_true", help="overwrite an existing review file")
    p.set_defaults(func=cmd_prepare)

    u = sub.add_parser("upload", help="upload everything in the review file")
    u.add_argument("folder")
    u.add_argument("--dry-run", action="store_true", help="show what would be uploaded, upload nothing")
    u.add_argument("--comment", help="edit summary (default from config.yaml)")
    u.set_defaults(func=cmd_upload)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
