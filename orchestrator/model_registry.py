"""Model folder registry: any .gguf, anywhere on disk.

The dashboard dropdown and the CLI both resolve models through here.
models/ in the repo is always searched; extra folders the user adds
(dashboard "Add folder" or `tetherflow.py models --add <folder>`) are
remembered in .tetherflow-model-dirs.json at the repo root, so a model
library on D:\\ or an external drive just works — no copying 8 GB
files into the repo.
"""
import json
import os
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_FILE = REPO_ROOT / ".tetherflow-model-dirs.json"


def _raw_dirs():
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        return data.get("dirs", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        return []


def load_dirs():
    """Registered folders that currently exist. Raw list is never
    rewritten from this filtered view: an unplugged drive must not
    lose its registration (audit2 H1, landed late)."""
    out = []
    for d in _raw_dirs():
        p = Path(str(d))
        if p.is_dir() and p not in out:
            out.append(p)
    return out


def save_dirs(dirs):
    tmp = REGISTRY_FILE.with_name(
        REGISTRY_FILE.name + "." + str(os.getpid()) + "." + str(threading.get_ident()) + ".tmp")
    tmp.write_text(json.dumps({"dirs": [str(d) for d in dirs]}, indent=2),
                   encoding="utf-8")
    tmp.replace(REGISTRY_FILE)


def add_dir(folder):
    """Register a folder. Returns (folder_path, gguf_count)."""
    p = Path(str(folder)).expanduser()
    if not p.is_dir():
        raise ValueError("not a folder: " + str(folder))
    p = p.resolve()
    raw = _raw_dirs()
    if str(p) not in raw:
        raw.append(str(p))
        save_dirs(raw)
    return p, len(_ggufs(p))


def remove_dir(folder):
    raw_p = Path(str(folder)).expanduser()
    targets = {os.path.normcase(str(raw_p))}
    try:
        targets.add(os.path.normcase(str(raw_p.resolve())))
    except OSError:
        pass
    raw = [d for d in _raw_dirs() if os.path.normcase(str(d)) not in targets]
    save_dirs(raw)
    return load_dirs()


def search_dirs(config):
    """models/ first, then registered folders, de-duplicated."""
    dirs = [REPO_ROOT / config["paths"]["models_dir"]]
    for d in load_dirs():
        if d not in dirs:
            dirs.append(d)
    return dirs


def _ggufs(folder):
    # Windows glob is case-insensitive: *.gguf already matches .GGUF,
    # so dedupe by lowercase name or every file counts twice.
    seen = {}
    for f in list(folder.glob("*.gguf")) + list(folder.glob("*.GGUF")):
        seen.setdefault(f.name.lower(), f)
    return [seen[k] for k in sorted(seen)]


def all_model_files(config):
    """Every .gguf across all search dirs, name-sorted. Duplicates:
    first dir wins, never silently."""
    seen = {}
    for d in search_dirs(config):
        if not d.is_dir():
            continue
        for f in _ggufs(d):
            if f.name in seen and seen[f.name] != f:
                print("note: duplicate model name " + f.name + " in " +
                      str(f.parent) + " shadowed by " + str(seen[f.name].parent) + ".")
            seen.setdefault(f.name, f)
    return [seen[name] for name in sorted(seen)]


def find_model(config, name):
    """Exact filename first, then substring match (so 3B still works).
    Returns a Path or None."""
    files = all_model_files(config)
    for f in files:
        if f.name.lower() == name.lower():
            return f
    import re
    pat = re.compile(r"(?<![0-9A-Za-z])" + re.escape(name) + r"(?![0-9])", re.I)
    matches = [f for f in files if pat.search(f.name)]
    if matches:
        if len(matches) > 1:
            print("note: " + str(len(matches)) + " models match '" + name +
                  "', using " + matches[0].name + ".")
        return matches[0]
    return None
