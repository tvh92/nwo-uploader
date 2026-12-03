"""What the window remembers (_settings.json) and its own log, one file per day (_logs)."""
import json
import time
from pathlib import Path

import wikicore as wc

SETTINGS = wc.HERE / "_settings.json"
LOG_DIR = wc.HERE / "_logs"
LOG_KEEP_DAYS = 30
RECENT = 10                                     # recent wikis / folders kept in the dropdowns


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(values):
    try:
        SETTINGS.write_text(json.dumps(values, indent=2), encoding="utf-8")
    except OSError:
        pass


def update_settings(**values):
    save_settings({**load_settings(), **values})


def remember_recent(settings, key, value):
    """settings[key] with value moved to the front, at most RECENT long (the list is also returned)."""
    recent = [value] + [v for v in settings.get(key, []) if v != value]
    settings[key] = recent[:RECENT]
    return settings[key]


def wiki_settings(settings, api):
    """What was last used on one wiki: {'game': code, 'extra': 'Cat A; Cat B'} (may be empty)."""
    return (settings.get("per_wiki") or {}).get(api) or {}


def set_wiki_settings(settings, api, **values):
    per = settings.setdefault("per_wiki", {})
    per[api] = {**per.get(api, {}), **values}
    return settings


def prune_logs(folder, keep_days=LOG_KEEP_DAYS, now=None):
    """Delete the window's day logs older than keep_days."""
    cutoff = (now or time.time()) - keep_days * 86400
    for f in Path(folder).glob("*.txt") if Path(folder).is_dir() else ():
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass
