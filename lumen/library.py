"""User library: characters, saved styles, snippets, and prompt history."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

from . import config

_LOCK = threading.Lock()
EMPTY = {"characters": [], "styles": [], "snippets": [], "history": []}


def load() -> dict:
    with _LOCK:
        return _read()


def _read() -> dict:
    try:
        data = json.loads(config.LIBRARY_FILE.read_text("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
    except (OSError, ValueError):
        data = {}
    return {k: list(data.get(k) or []) for k in EMPTY}


def _write(data: dict) -> None:
    config.LIBRARY_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = config.LIBRARY_FILE.with_name(f".{config.LIBRARY_FILE.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, config.LIBRARY_FILE)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _clean_character(c: dict) -> dict:
    refs = [str(p) for p in (c.get("refs") or []) if isinstance(p, str) and Path(p).is_file()][:6]
    return {"id": str(c.get("id") or uuid.uuid4().hex[:10]), "name": str(c.get("name") or "未命名角色")[:40],
            "desc": str(c.get("desc") or "")[:2000], "tags": [str(t)[:20] for t in (c.get("tags") or [])][:12],
            "color": str(c.get("color") or "#c9a46a")[:16], "refs": refs, "updated": time.time()}


def _clean_style(s: dict) -> dict:
    return {"id": str(s.get("id") or uuid.uuid4().hex[:10]), "name": str(s.get("name") or "我的风格")[:40],
            "prompt": str(s.get("prompt") or "")[:2000], "negative": str(s.get("negative") or "")[:1000],
            "updated": time.time()}


def _clean_snippet(s: dict) -> dict:
    return {"id": str(s.get("id") or uuid.uuid4().hex[:10]), "label": str(s.get("label") or "")[:40],
            "text": str(s.get("text") or "")[:1000], "group": str(s.get("group") or "自定义")[:20]}


CLEANERS = {"characters": _clean_character, "styles": _clean_style, "snippets": _clean_snippet}


def upsert(kind: str, item: dict) -> dict:
    if kind not in CLEANERS or not isinstance(item, dict):
        raise ValueError("无效的条目类型")
    clean = CLEANERS[kind](item)
    with _LOCK:
        data = _read()
        items = [x for x in data[kind] if x.get("id") != clean["id"]]
        items.insert(0, clean)
        data[kind] = items[:300]
        _write(data)
    return clean


def remove(kind: str, item_id: str) -> None:
    if kind not in CLEANERS:
        raise ValueError("无效的条目类型")
    with _LOCK:
        data = _read()
        data[kind] = [x for x in data[kind] if x.get("id") != item_id]
        _write(data)


def remember_prompt(mode: str, prompt: str) -> dict | None:
    prompt = prompt.strip()
    if not prompt:
        return None
    entry = {"mode": mode, "prompt": prompt[:3000], "at": time.time()}
    with _LOCK:
        data = _read()
        hist = [h for h in data["history"] if h.get("prompt") != entry["prompt"]]
        hist.insert(0, entry)
        data["history"] = hist[:120]
        _write(data)
    return entry
