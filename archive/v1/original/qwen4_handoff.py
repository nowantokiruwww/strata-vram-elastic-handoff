"""Global ComfyUI -> Qwen4 VRAM handoff.

Every POST /prompt reserves Qwen4's elastic VRAM (both GPUs) before the queue
accepts the job.  A small monitor frees ComfyUI's image models when the queue
goes idle and then restores Qwen4's expert cache.  This applies to UI, API,
skill and other-session submissions alike.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

QWEN4_URL = "http://127.0.0.1:8080"
QWEN4_PROFILE = "/home/chen/.local/state/strata/launch/q4iq4.json"
COMFY_URL = "http://127.0.0.1:8188"
RESERVE_MIB = 13000
IDLE_GRACE_S = 2.0

_cond = threading.Condition()
_active = False
_cleaning = False
_pending = 0
_monitor = None


def _request(url, payload=None, key="", timeout=300):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST" if payload is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def _qwen4(path, payload=None, timeout=300):
    key = json.load(open(QWEN4_PROFILE)).get("api_key", "")
    return _request(QWEN4_URL + path, payload, key=key, timeout=timeout)


def _elastic():
    try:
        return bool(_qwen4("/v1/status", timeout=5).get("vram", {}).get("elastic"))
    except Exception:
        return False


def _queue_empty():
    try:
        q = _request(COMFY_URL + "/queue", timeout=5)
        return not (q.get("queue_running") or q.get("queue_pending"))
    except Exception:
        return False


def _comfy_free():
    try:
        _request(COMFY_URL + "/free", {"unload_models": True, "free_memory": True}, timeout=10)
    except Exception as e:
        print("[qwen4-handoff] ComfyUI /free failed:", e, flush=True)


def _monitor_loop():
    global _active, _cleaning
    while True:
        time.sleep(0.5)
        with _cond:
            if not _active or _pending or _cleaning:
                continue
        if not _queue_empty():
            continue
        # Do not tear down between two prompts that are a fraction of a second apart.
        time.sleep(IDLE_GRACE_S)
        with _cond:
            if not _active or _pending or _cleaning:
                continue
            _cleaning = True
        try:
            _comfy_free()
            time.sleep(5.0)              # ComfyUI's worker consumes its /free flags
            _qwen4("/v1/vram", {"reserve_mib": None}, timeout=300)
        except Exception as e:
            print("[qwen4-handoff] cleanup failed:", e, flush=True)
        finally:
            with _cond:
                _active = False
                _cleaning = False
                _cond.notify_all()


def _ensure_monitor():
    global _monitor
    if _monitor is None:
        _monitor = threading.Thread(target=_monitor_loop, name="qwen4-vram-handoff", daemon=True)
        _monitor.start()


def before_prompt():
    """Call before the prompt is queued; returns True if this prompt owns a reservation slot."""
    global _active, _pending
    with _cond:
        while _cleaning:
            _cond.wait(0.5)
        if _active:
            _pending += 1
            return True
        if not _elastic():
            print("[qwen4-handoff] Qwen4 elastic VRAM not available; skipping", flush=True)
            return False
        # Keep reservations serialized while the blocking Qwen4 call runs.
        try:
            _qwen4("/v1/vram", {"reserve_mib": RESERVE_MIB}, timeout=300)
        except Exception as e:
            print("[qwen4-handoff] Qwen4 reserve failed:", e, flush=True)
            return False
        _active = True
        _pending += 1
        _ensure_monitor()
        return True


def prompt_queued():
    global _pending
    with _cond:
        _pending = max(0, _pending - 1)
        _cond.notify_all()
