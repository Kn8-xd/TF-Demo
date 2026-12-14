"""Model folder registry: any .gguf, anywhere on disk.

The dashboard dropdown and the CLI both resolve models through here.
models/ in the repo is always searched; extra folders the user adds
(dashboard "Add folder" or `tetherflow.py models --add <folder>`) are
remembered in .tetherflow-model-dirs.json at the repo root, so a model
library on D:\\ or an external drive just works — no copying 8 GB
files into the repo.
"""
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_FILE = REPO_ROOT / ".tetherflow-model-dirs.json"


def load_dirs():
    """Registered extra model folders (existing dirs only)."""
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        dirs = data.get("dirs", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        return []
    out = []
    for d in dirs:
        p = Path(str(d))
        if p.is_dir() and p not in out:
            out.append(p)
    return out


def save_dirs(dirs):
    REGISTRY_FILE.write_text(
        json.dumps({"dirs": [str(d) for d in dirs]}, indent=2),
        encoding="utf-8")


def add_dir(folder):
    """Register a folder. Returns (folder_path, gguf_count)."""
    p = Path(str(folder)).expanduser()
    if not p.is_dir():
        raise ValueError("not a folder: " + str(folder))
    p = p.resolve()
    dirs = load_dirs()
    if p not in dirs:
        dirs.append(p)
        save_dirs(dirs)
    return p, len(list(p.glob("*.gguf")))


def remove_dir(folder):
    p = Path(str(folder)).expanduser()
    dirs = [d for d in load_dirs() if str(d) != str(p) and d != p]
    save_dirs(dirs)
    return dirs


def search_dirs(config):
    """models/ first, then registered folders, de-duplicated."""
    dirs = [REPO_ROOT / config["paths"]["models_dir"]]
    for d in load_dirs():
        if d not in dirs:
            dirs.append(d)
    return dirs


def all_model_files(config):
    """Every .gguf across all search dirs, name-sorted, de-duplicated
    by filename (first dir wins)."""
    seen = {}
    for d in search_dirs(config):
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.gguf")):
            seen.setdefault(f.name, f)
    return [seen[name] for name in sorted(seen)]


def find_model(config, name):
    """Exact filename first, then substring match (so 3B still works).
    Returns a Path or None."""
    files = all_model_files(config)
    for f in files:
        if f.name == name:
            return f
    matches = [f for f in files if name in f.name]
    if matches:
        if len(matches) > 1:
            print("note: " + str(len(matches)) + " models match '" + name +
                  "', using " + matches[0].name + ".")
        return matches[0]
    return None
