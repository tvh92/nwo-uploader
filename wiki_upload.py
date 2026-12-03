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
    if args.kind and args.kind not in cfg["kinds"]:
        sys.exit(f"Unknown kind '{args.kind}'. Known: {', '.join(cfg['kinds'])}")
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
    an.load()
    if args.game and args.game not in an.games:
        sys.exit(f"Unknown game code '{args.game}'. Known: {', '.join(an.games)}")
    entries = an.scan(folder, default_game=args.game, done_names=wc.read_log(folder))
    if not entries:
        sys.exit("No image files found.")
    if args.kind:
        for e in entries:
            e.kind, e.kind_locked, e.kind_reason = args.kind, True, "--kind"
        an.analyse(entries)

    lines = [
        f"# Wiki: {an.api}  ({an.site_name})",
        f"# Batch: game if unclear={args.game or '(none)'}  kind={args.kind or '(from articles)'}",
        "# Edit freely. Each file starts at a '==== filename' line; everything until the next",
        "# '====' line is uploaded as that file's page. Lines starting with '#' are notes and",
        "# are never uploaded. Delete a whole block to skip that file.",
        f"# '==== name {REPLACE_MARK}' uploads a new version of the wiki's file of that name; the wiki",
        "# keeps that file's page text. A '#=== name' line is a file left out: make it '====' to add it.",
        "",
    ]
    warn_count = 0
    for e in entries:
        if e.status in ("done", "same"):
            continue
        mark = f" {REPLACE_MARK}" if e.replace else ""
        lines.append(f"{'====' if e.include or not e.replace else '#==='} {e.path.name}{mark}")
        if e.game_reason and e.game:
            lines.append(f"# game: {e.game} (from {e.game_reason})")
        if e.kind_reason and e.kind_reason != "--kind":
            lines.append(f"# kind: {e.kind} (from {e.kind_reason})")
        for lvl, text in e.notes:
            lines.append(f"# {'WARNING: ' if lvl != 'info' else 'note: '}{text}")
            warn_count += lvl != "info"
        if not e.replace:            # a replacement's page text is never used
            lines.append(an.page_text(e, args.category or []))
    review.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {review} ({len(entries)} files, {warn_count} warnings)")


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
    done = wc.read_log(folder)
    wiki = wc.Wiki(api)
    on_wiki = wiki.file_info([n for n, _, r in entries if r])
    todo = []
    for n, t, r in entries:
        if r:      # replace only while it still differs from the wiki's copy
            if (folder / n).exists() and (on_wiki.get(n) or {}).get("sha1") != wc.file_sha1(folder / n):
                todo.append((n, t, r))
        elif n not in done:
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
    except wc.WikiError as ex:
        sys.exit(str(ex))

    ok = fail = 0
    for n, text, repl in todo:
        comment = args.comment or (cfg.get("reupload_comment") if repl else None) or cfg["comment"]
        good, why = wiki.upload(folder / n, n, text, comment, replace=repl)
        wc.append_log(folder, good, n, why)
        ok += good
        fail += not good
        print(f"{'REPL' if why == 'replaced' else 'OK  '}  {n}" if good else f"FAIL  {n}: {why}")
        time.sleep(cfg.get("delay_seconds", 1))
    print(f"\nDone: {ok} uploaded, {fail} failed. Rerun 'upload' to retry failures.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare", help="write the review file for a folder")
    p.add_argument("folder")
    p.add_argument("--wiki", help="wiki to upload to: a Fandom name (ratchetandclank), a Fandom address "
                                  "(with language: x.fandom.com/de) or any MediaWiki address; default from config")
    p.add_argument("--game", help="game if unclear (Module:Codename code, e.g. rc16, ra); 'from RA' in a "
                                  "filename or an article categorised for one game wins over it")
    p.add_argument("--kind", help="force one kind for all files (default: read from each article)")
    p.add_argument("--category", action="append", help="extra category (repeatable), without 'Category:'")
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
