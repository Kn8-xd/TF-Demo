# backend/ram.py - Free-RAM helper (Module 5, Step 7). Lists (dry run) or closes
# user-level apps from the same allowlist as free_ram.ps1. Never touches
# system processes, antivirus, adb, Python, or llama-server: only names in
# ALLOWLIST are ever matched, and close is opt-in (dry_run defaults True).
"""psutil-based. Dry run returns the would-close list + total MB; close mode
terminates them and reports what was closed. Keep ALLOWLIST in sync with
free_ram.ps1 (PowerShell) - same apps, same intent.
"""
import os

import psutil

# Same allowlist as free_ram.ps1. Windows process names, matched case-insensitively.
ALLOWLIST = {
    "chrome.exe", "opera.exe", "zen.exe", "msedge.exe", "firefox.exe",
    "brave.exe", "discord.exe", "spotify.exe", "steam.exe", "slack.exe",
    "telegram.exe", "whatsapp.exe",
}


def free_ram(dry_run=True):
    """Return {"dry_run", "processes": [{"name","pid","mb"}], "total_mb",
    "closed", "count"}. In dry-run mode nothing is closed. In close mode each
    matched process is terminated, then force-killed if it lingers."""
    found = []
    total_mb = 0.0
    for proc in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name not in ALLOWLIST:
                continue
            mem = proc.info.get("memory_info")
            rss = mem.rss if mem else 0
            mb = round(rss / 1024 ** 2, 1)
            found.append({"name": proc.info.get("name"), "pid": proc.info["pid"], "mb": mb,
                          "_create_time": proc.info.get("create_time")})
            total_mb += mb
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    total_mb = round(total_mb, 1)
    closed = False
    closed_count = 0
    # Audit I7: close mode must never fire in mock mode (a test run
    # really terminated the developer's browser).
    if not dry_run and os.environ.get("TETHERFLOW_MOCK", "") in ("1", "2"):
        return {"dry_run": True, "processes": found, "total_mb": total_mb,
                "closed": False, "count": 0,
                "note": "close refused in mock mode"}
    if not dry_run:
        procs = []
        for item in found:
            try:
                p = psutil.Process(item["pid"])
                # PID-reuse guard: browser exits, PID recycled by
                # llama-server/python, we must not kill our own stack.
                if (p.name().lower() not in ALLOWLIST
                        or p.create_time() != item.get("_create_time")):
                    continue
                p.terminate()
                procs.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if procs:
            gone, alive = psutil.wait_procs(procs, timeout=3)
            closed_count = len(gone)
            for p in alive:
                try:
                    p.kill()
                    closed_count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        closed = closed_count > 0
    # count = actually closed in close mode (attempted != closed when
    # AccessDenied); in dry-run it is the would-close count.
    for item in found:
        item.pop("_create_time", None)
    return {"dry_run": dry_run, "processes": found, "total_mb": total_mb,
            "closed": closed,
            "count": len(found) if dry_run else closed_count}
