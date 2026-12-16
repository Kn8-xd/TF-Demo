"""Backend telemetry (Module 5, Step 3). Fetches live metrics from
llama-server (/metrics, /health, /props) + the orchestrator state, parses
them into a Metrics-shaped dict, and caches for 1s so the dashboard's
1s poll never hits llama-server more than once per second.
No custom metrics collector, no DB. Reuses llama-server's endpoints.
In mock mode (TETHERFLOW_MOCK=1) it returns the Module 1 mock numbers,
so the backend is testable with no hardware.

Known gaps in v1 (marked TODO below, not hidden):
- Per-device `temp_c` inside `/api/metrics` is None (live phone temperature
  + battery are served on `/api/devices` every 4s so telemetry never spawns
  adb per second during generation).
- link_latency_ms is None (USB round-trip not measured in v1).
"""

import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend._util import call_quiet, is_mock  # noqa: E402
from orchestrator.cli import do_fit  # noqa: E402

CACHE_TTL_S = 1.0
_cache = {"value": None, "fetched_at": 0.0}
_refresh_lock = threading.Lock()
_ttft_lock = threading.Lock()
_client_lock = threading.Lock()
_http_client = None
_ORIG_URLOPEN = urllib.request.urlopen


def _get_client():
    global _http_client
    with _client_lock:
        if _http_client is None or _http_client.is_closed:
            _http_client = httpx.Client(trust_env=False)
        return _http_client


def close_client():
    global _http_client
    with _client_lock:
        if _http_client is not None:
            try:
                _http_client.close()
            except Exception:
                pass
            _http_client = None


class _TelResp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self):
        return self._body


def _urlopen_local(url, timeout=1):
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(url, timeout=timeout)
    r = _get_client().get(url, timeout=timeout)
    return _TelResp(r.status_code, r.content)
# Instant tok/s state (audit I5): previous cumulative sample per run.
_prev_sample = {"run_id": None, "comp_tokens": None, "comp_seconds": None,
                "rate": 0.0, "rate_at": 0.0}
# Last measured first-token time from the chat stream (audit: TTFT -1).
_last_ttft = {"ms": -1, "at": 0.0}
# /props model name cannot change mid-run; cache per run_id (audit I8).
_props_cache = {"run_id": None, "model_name": None}


def record_ttft(ms):
    with _ttft_lock:
        _last_ttft["ms"] = int(ms)
        _last_ttft["at"] = time.time()


def _ttft_ms():
    with _ttft_lock:
        if _last_ttft["ms"] >= 0 and (time.time() - _last_ttft["at"]) < 600:
            return _last_ttft["ms"]
        return -1


def _read_run_assignments(run_dir):
    """Read the layer assignments for this run from run.json (written by
    do_up, the source of truth for the run). Returns (assignments,
    phone_proof_kb), or (None, 0) if run.json is missing / unreadable /
    has no assignments. phone_proof_kb is the measured proof from `up`
    (shell RSS or the agent's proof_delta_kb — already transport-aware
    when written), so telemetry needs no live adb probe per refresh."""
    if not run_dir:
        return None, 0
    try:
        data = json.loads((Path(str(run_dir)) / "run.json").read_text(encoding="utf-8"))
    except Exception:
        return None, 0
    assignments = data.get("assignments") if isinstance(data, dict) else None
    if not isinstance(assignments, list):
        return None, 0
    proof_kb = data.get("phone_vm_rss_kb") or 0
    return assignments, proof_kb if isinstance(proof_kb, (int, float)) else 0


def _fetch_json(url, timeout=1):
    """GET a JSON endpoint, return the dict or None on any failure."""
    try:
        with _urlopen_local(url, timeout=timeout) as r:
            if r.status != 200:
                return None
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _fetch_text(url, timeout=1):
    """GET a text endpoint (Prometheus /metrics), return the text or None."""
    try:
        with _urlopen_local(url, timeout=timeout) as r:
            if r.status != 200:
                return None
            return r.read().decode("utf-8")
    except Exception:
        return None


def _parse_prometheus(text):
    """Parse Prometheus text into {metric_name: float}. Skips # HELP /
    # TYPE lines and any line that does not parse. Labels are dropped
    (metric{label="x"} -> metric). Returns {} on bad input."""
    out = {}
    if not text:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[0].split("{", 1)[0]
        try:
            out[name] = float(parts[1])
        except ValueError:
            continue
    return out


def _mock_metrics():
    """Module 1 mock numbers, so the backend is testable with no hardware."""
    now = int(time.time())
    return {
        "schema_version": "1.0",
        "run_id": "mock",
        "timestamp_unix": now,
        "model_name": "Qwen2.5-3B-Instruct-Q4_K_M.gguf",
        "mode": "mock",
        "tokens_per_sec": 4.5,
        "time_to_first_token_ms": 5200,
        "total_tokens": 128,
        "elapsed_ms": 30000,
        "link_latency_ms": None,
        "link_type": "mock",
        "per_device": [
            {"device_id": "laptop", "ram_used_gb": 1.8, "ram_peak_gb": 1.8, "temp_c": None, "layer_count": 24},
            {"device_id": "phone", "ram_used_gb": 0.6, "ram_peak_gb": 0.6, "temp_c": 32.0, "layer_count": 12},
        ],
        "status": "running",
        "error": None,
    }


def _elapsed_ms(started):
    """ms since the state's "started" string ("%Y-%m-%d %H:%M:%S"). 0 if
    it cannot be parsed."""
    if not started:
        return 0
    try:
        t = time.strptime(str(started), "%Y-%m-%d %H:%M:%S")
        return max(0, int((time.time() - time.mktime(t)) * 1000))
    except Exception:
        return 0


def _refresh():
    """Build a fresh Metrics dict from the live sources. Never raises:
    on any failure it returns a down/failed Metrics dict, so the
    endpoint never 500s."""
    now = int(time.time())
    if is_mock():
        return _mock_metrics()
    # State file directly, NOT do_status: that ran 2 adb spawns every
    # second during generation, contending with the RPC link itself
    # (audit2 #5). Health check below is the liveness proof.
    from orchestrator import process_manager as pm
    status = pm.load_state() or {"status": "down", "reason": "no state file"}
    model_name = status.get("model") or "unknown"
    run_id = "none"
    run_dir = status.get("run_dir") if isinstance(status, dict) else None
    if run_dir:
        run_id = Path(str(run_dir)).name
    server_port = status.get("server_port", 8080) if isinstance(status, dict) else 8080
    base = "http://127.0.0.1:" + str(server_port)
    if not isinstance(status, dict) or status.get("status") != "up":
        return {
            "schema_version": "1.0",
            "run_id": run_id,
            "timestamp_unix": now,
            "model_name": model_name,
            "mode": "laptop_only",
            "tokens_per_sec": 0.0,
            "time_to_first_token_ms": -1,
            "total_tokens": 0,
            "elapsed_ms": 0,
            "link_latency_ms": None,
            "link_type": "adb",
            "per_device": [],
            "status": "down",
            "error": None,
        }
    health = _fetch_json(base + "/health")
    if health is None or health.get("status") != "ok":
        return {
            "schema_version": "1.0",
            "run_id": run_id,
            "timestamp_unix": now,
            "model_name": model_name,
            "mode": "laptop_only",
            "tokens_per_sec": 0.0,
            "time_to_first_token_ms": -1,
            "total_tokens": 0,
            "elapsed_ms": _elapsed_ms(status.get("started")),
            "link_latency_ms": None,
            "link_type": "adb",
            "per_device": [],
            "status": "failed",
            "error": "TF-API-003: llama-server unreachable (state says up, /health does not answer).",
        }
    if _props_cache["run_id"] == run_id and _props_cache["model_name"]:
        model_name = _props_cache["model_name"]
    else:
        props = _fetch_json(base + "/props") or {}
        if props.get("model"):
            model_name = str(props["model"]).split("/")[-1].split("\\")[-1]
            _props_cache["run_id"] = run_id
            _props_cache["model_name"] = model_name
    metrics = _parse_prometheus(_fetch_text(base + "/metrics"))
    # tokens/sec = completion tokens / completion seconds, when both exist.
    # Metric names vary by llama.cpp version, so try the known names and
    # fall back to 0.0 (no tokens measured yet) rather than crashing.
    comp_tokens = None
    comp_seconds = None
    for name in ("llamacpp:completion_tokens_total", "llamacpp:tokens_predicted_total"):
        if name in metrics:
            comp_tokens = metrics[name]
            break
    for name in ("llamacpp:completion_tokens_seconds_total", "llamacpp:tokens_predicted_seconds_total"):
        if name in metrics:
            comp_seconds = metrics[name]
            break
    prompt_tokens = None
    for name in ("llamacpp:prompt_tokens_total", "llamacpp:prompt_tokens_processed_total"):
        if name in metrics:
            prompt_tokens = metrics[name]
            break
    # Instant rate from the delta since the last sample (audit I5: the
    # old lifetime average barely moved and did not match the streaming
    # speed in front of the judges). Idle -> decays to 0 after ~3s.
    tokens_per_sec = 0.0
    now_s = time.time()
    if comp_tokens is not None and comp_seconds is not None:
        prev = _prev_sample
        if prev["run_id"] != run_id:
            # New run: previous rate/TTFT must not bleed across (#10).
            prev["rate"] = 0.0
            prev["rate_at"] = 0.0
            with _ttft_lock:
                _last_ttft["ms"] = -1
                _last_ttft["at"] = 0.0
        if (prev["run_id"] == run_id and prev["comp_tokens"] is not None
                and comp_tokens > prev["comp_tokens"]):
            d_tokens = comp_tokens - prev["comp_tokens"]
            d_seconds = comp_seconds - prev["comp_seconds"]
            if d_seconds > 0.05:
                prev["rate"] = round(d_tokens / d_seconds, 2)
                prev["rate_at"] = now_s
        prev["run_id"] = run_id
        prev["comp_tokens"] = comp_tokens
        prev["comp_seconds"] = comp_seconds
        if now_s - prev["rate_at"] < 3.0:
            tokens_per_sec = prev["rate"]
    total_tokens = 0
    if comp_tokens is not None:
        total_tokens += int(comp_tokens)
    if prompt_tokens is not None:
        total_tokens += int(prompt_tokens)
    # Per-device layer counts + RAM from run.json (written by do_up, the
    # source of truth for this run). Falls back to do_fit only if run.json
    # is missing. This avoids re-running the full fit on every metrics
    # refresh (was ~3-8s, now ~0.3s). Temp is None in v1 (TODO: live phone
    # probe).
    per_device = []
    mode = "laptop_only"
    assignments, phone_proof_kb = _read_run_assignments(run_dir)
    if assignments is None:
        try:
            import argparse
            plan = call_quiet(do_fit, argparse.Namespace(model=model_name))
            assignments = plan.get("assignments", [])
        except Exception:
            assignments = []
    for a in assignments:
        ram_gb = round(float(a.get("est_ram_gb", 0)), 3)
        if a.get("device") == "phone" and phone_proof_kb > 0:
            # Measured proof beats the planner estimate for the phone.
            ram_gb = round(phone_proof_kb / 1024 / 1024, 3)
        per_device.append({
            "device_id": a.get("device_id", a.get("device", "?")),
            "ram_used_gb": ram_gb,
            "ram_peak_gb": ram_gb,
            "temp_c": None,  # TODO: live phone probe (see module docstring)
            "layer_count": int(a.get("layer_count", 0)),
        })
        if a.get("device") == "phone" and int(a.get("layer_count", 0)) > 0:
            mode = "split"
    return {
        "schema_version": "1.0",
        "run_id": run_id,
        "timestamp_unix": now,
        "model_name": model_name,
        "mode": mode,
        "tokens_per_sec": tokens_per_sec,
        "time_to_first_token_ms": _ttft_ms(),
        "total_tokens": total_tokens,
        "elapsed_ms": _elapsed_ms(status.get("started")),
        "link_latency_ms": None,  # TODO: measure the USB round-trip
        "link_type": "none" if mode == "laptop_only" else "adb",
        "per_device": per_device,
        "status": "running",
        "error": None,
    }


def get_metrics():
    """Return the cached Metrics dict if it is fresh (<1s old), else
    refresh it. Never raises."""
    now = time.time()
    if _cache["value"] is not None and (now - _cache["fetched_at"]) < CACHE_TTL_S:
        return _cache["value"]
    # Single-flight (audit I8): concurrent polls past TTL used to each
    # run a full refresh. One refreshes; the rest serve the stale value.
    if not _refresh_lock.acquire(blocking=False):
        if _cache["value"] is not None:
            return _cache["value"]
        _refresh_lock.acquire()
    try:
        value = _refresh()
    except Exception:
        value = _cache["value"]
        if value is None:
            value = _mock_metrics() if is_mock() else {
                "schema_version": "1.0", "run_id": "none", "timestamp_unix": int(now),
                "model_name": "unknown", "mode": "laptop_only", "tokens_per_sec": 0.0,
                "time_to_first_token_ms": -1, "total_tokens": 0, "elapsed_ms": 0,
                "link_latency_ms": None, "link_type": "adb", "per_device": [],
                "status": "failed", "error": "TF-API-003: telemetry refresh failed.",
            }
    finally:
        _refresh_lock.release()
    _cache["value"] = value
    _cache["fetched_at"] = time.time()
    return value

