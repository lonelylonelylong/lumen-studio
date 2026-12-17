"""HTTP server: static web app, JSON API and a Server-Sent-Events stream."""
from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, grok, library, workflows
from .engine import BUS, Engine

ENGINE: Engine | None = None
STATIC = {"/": "index.html", "/app.css": "app.css", "/app.js": "app.js", "/presets.js": None,
          "/favicon.svg": "favicon.svg"}
TYPES = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
         ".json": "application/json"}


def allowed_file(p: Path) -> bool:
    try:
        rp = p.resolve()
    except OSError:
        return False
    if rp.suffix.lower() not in config.IMAGE_EXTS or not rp.is_file():
        return False
    roots = [config.OUTPUT_DIR, config.UPLOAD_DIR, config.COMFY_INPUT, config.COMFY_OUTPUT]
    if any(rp.is_relative_to(r.resolve()) for r in roots):
        return True
    if ENGINE and ENGINE.is_known_image(str(rp)):
        return True
    lib = library.load()
    for c in lib["characters"]:
        for x in c.get("refs", []):
            try:
                if str(rp) == str(Path(x).resolve()):
                    return True
            except OSError:
                continue
    return False


def _open_url(url: str) -> None:
    if sys.platform == "darwin" and Path("/usr/bin/open").exists():
        subprocess.run(["/usr/bin/open", url], capture_output=True, timeout=10)
    else:
        webbrowser.open(url)


def _open_in_file_manager(p: Path, reveal: bool = False) -> None:
    if sys.platform == "darwin":
        cmd = ["/usr/bin/open", "-R", str(p)] if reveal else ["/usr/bin/open", str(p)]
        subprocess.run(cmd, capture_output=True, timeout=10)
    elif sys.platform == "win32":
        if reveal:
            subprocess.run(["explorer", "/select,", str(p)], capture_output=True, timeout=10)
        else:
            os.startfile(str(p))  # type: ignore[attr-defined]
    else:
        opener = shutil.which("xdg-open")
        if not opener:
            raise RuntimeError("未找到 xdg-open，无法打开文件管理器")
        target = p.parent if reveal else p
        subprocess.run([opener, str(target)], capture_output=True, timeout=10)


def _trash_path(f: Path, required: bool = False) -> None:
    if not f.exists():
        return
    if sys.platform == "darwin":
        res = subprocess.run(
            ["/usr/bin/osascript", "-e", "on run argv",
             "-e", 'tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)',
             "-e", "end run", "--", str(f)],
            capture_output=True, text=True, timeout=15,
        )
        if res.returncode != 0 and f.exists() and required:
            detail = (res.stderr or "").strip() or "请检查 Finder 自动化权限"
            raise RuntimeError(f"无法将文件移入废纸篓：{detail}")
        return
    if sys.platform.startswith("linux"):
        for tool in (["gio", "trash"], ["trash-put"]):
            exe = shutil.which(tool[0])
            if exe:
                res = subprocess.run([exe, *tool[1:], str(f)], capture_output=True, text=True, timeout=15)
                if res.returncode == 0 or not f.exists():
                    return
                if required:
                    raise RuntimeError(f"无法将文件移入废纸篓：{(res.stderr or '').strip() or tool[0]}")
                return
        trash_files = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "Trash/files"
        trash_files.mkdir(parents=True, exist_ok=True)
        dest = trash_files / f.name
        if dest.exists():
            dest = trash_files / f"{f.stem}_{uuid.uuid4().hex[:6]}{f.suffix}"
        shutil.move(str(f), str(dest))
        return
    if required:
        raise RuntimeError("当前系统暂不支持移入回收站，请在文件管理器中手动删除")


def local_assets(scope: str = "output", offset: int = 0, limit: int = 24, query: str = "") -> dict:
    if scope not in ("input", "output"):
        raise ValueError("未知素材类型")
    offset = max(0, offset)
    limit = max(1, min(100, limit))
    q = query.strip().casefold()
    roots = ((config.COMFY_INPUT, config.UPLOAD_DIR)
             if scope == "input"
             else (config.OUTPUT_DIR, config.COMFY_OUTPUT))
    seen: set[str] = set()
    items: list[tuple[float, str, int]] = []
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        for folder, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            directory = Path(folder)
            for name in names:
                if name.startswith(".") or q not in name.casefold():
                    continue
                p = directory / name
                if p.suffix.lower() not in config.IMAGE_EXTS:
                    continue
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    key = unicodedata.normalize("NFC", str(p.resolve())).casefold()
                    if key in seen:
                        continue
                    st = p.stat()
                except OSError:
                    continue
                if not 0 < st.st_size <= config.MAX_UPLOAD:
                    continue
                seen.add(key)
                items.append((st.st_mtime, str(p), st.st_size))
    items.sort(key=lambda x: (-x[0], x[1]))
    page = [{"name": Path(p).name, "path": p, "mtime": mt, "size": sz}
            for mt, p, sz in items[offset:offset + limit]]
    return {"items": page, "total": len(items), "offset": offset, "limit": limit,
            "has_more": offset + len(page) < len(items)}


def thumbnail(p: Path, size: int) -> Path:
    from PIL import Image, ImageOps
    st = p.stat()
    key = hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}|{size}".encode()).hexdigest()
    out = config.THUMB_DIR / f"{key}.webp"
    if not out.exists():
        config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            with Image.open(p) as im:
                im = ImageOps.exif_transpose(im)
                im.thumbnail((size, size))
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                im.save(tmp, "WEBP", quality=82)
            os.replace(tmp, out)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    return out


def start_comfy() -> dict:
    if ENGINE and ENGINE.comfy.online():
        return {"ok": True, "already": True}
    if not config.COMFY_START:
        raise ValueError("未配置 LUMEN_COMFY_START 启动脚本；请手动启动 ComfyUI，或直接使用 xAI Grok 引擎")
    has = subprocess.run([config.TMUX, "has-session", "-t", "=" + config.COMFY_TMUX], capture_output=True)
    if has.returncode != 0:
        log = config.LOG_DIR / "comfyui.log"
        cmd = f"exec {config.COMFY_START} >> '{log}' 2>&1"
        subprocess.run([config.TMUX, "new-session", "-d", "-s", config.COMFY_TMUX, cmd], check=True)
    return {"ok": True, "starting": True}


class Handler(BaseHTTPRequestHandler):
    server_version = "Lumen/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, TimeoutError):
            pass

    # ------------------------------------------------------------ guards
    def _guard(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self.send_error(HTTPStatus.FORBIDDEN)
            return False
        if self.command == "POST":
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return False
        return True

    def _json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _bytes(self, raw: bytes, ctype: str, cache: str = "no-cache"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 4 * 1024 * 1024:
            raise ValueError("请求过大")
        data = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("需要 JSON 对象")
        return data

    # ------------------------------------------------------------ GET
    def do_GET(self):  # noqa: N802
        if not self._guard():
            return
        u = urllib.parse.urlparse(self.path)
        qs = dict(urllib.parse.parse_qsl(u.query))
        try:
            if u.path in STATIC:
                if u.path == "/presets.js":
                    raw = b"export default " + config.PRESETS_FILE.read_bytes() + b";"
                    return self._bytes(raw, "text/javascript; charset=utf-8")
                f = config.WEB_DIR / STATIC[u.path]
                return self._bytes(f.read_bytes(), TYPES[f.suffix] + "; charset=utf-8")
            if u.path.startswith("/js/"):
                f = (config.WEB_DIR / u.path.lstrip("/")).resolve()
                if f.is_relative_to(config.WEB_DIR.resolve()) and f.is_file():
                    return self._bytes(f.read_bytes(), TYPES.get(f.suffix, "text/plain") + "; charset=utf-8")
                return self.send_error(404)
            if u.path == "/api/state":
                return self._json(self._state())
            if u.path == "/api/events":
                return self._events()
            if u.path == "/api/gallery":
                return self._json(ENGINE.gallery(int(qs.get("offset", 0)), min(200, int(qs.get("limit", 60))),
                                                 qs.get("mode", ""), qs.get("fav") == "1", qs.get("q", "")))
            if u.path == "/api/file":
                p = Path(qs.get("path", ""))
                if not allowed_file(p):
                    return self.send_error(404)
                if qs.get("thumb"):
                    t = thumbnail(p, max(64, min(1024, int(qs.get("thumb") or 384))))
                    return self._bytes(t.read_bytes(), "image/webp", "max-age=86400")
                ctype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
                         "bmp": "image/bmp"}.get(p.suffix.lower().lstrip("."), "image/png")
                return self._bytes(p.read_bytes(), ctype, "max-age=3600")
            if u.path == "/api/meta":
                p = Path(qs.get("path", ""))
                if not allowed_file(p):
                    return self.send_error(404)
                side = p.with_suffix(".json")
                return self._json(json.loads(side.read_text("utf-8")) if side.exists() else {})
            if u.path == "/api/local-assets":
                return self._json(local_assets(qs.get("scope", "output"), int(qs.get("offset", 0)),
                                               int(qs.get("limit", 24)), qs.get("q", "")))
            self.send_error(404)
        except (ValueError, KeyError, TypeError) as exc:
            self._json({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)

    def _state(self) -> dict:
        online = ENGINE.comfy.online()
        return {"app": config.APP_NAME, "version": config.VERSION,
                "engine": {"online": online, "grok": grok.status()},
                "modes": workflows.MODES, "jobs": ENGINE.jobs(), "library": library.load(),
                "output_dir": str(config.OUTPUT_DIR)}

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = BUS.subscribe()
        try:
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                try:
                    kind, data = q.get(timeout=15)
                    chunk = f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                except queue.Empty:
                    chunk = ": ping\n\n"
                self.wfile.write(chunk.encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            BUS.unsubscribe(q)
            self.close_connection = True

    # ------------------------------------------------------------ POST
    def do_POST(self):  # noqa: N802
        if not self._guard():
            return
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/upload":
                return self._upload()
            data = self._body()
            if path == "/api/jobs":
                spec = data.get("spec") or {}
                ids = ENGINE.enqueue(spec, data.get("count", 1), data.get("seed_mode", "random"))
                parts = spec.get("parts") if isinstance(spec.get("parts"), dict) else {}
                raw_prompt = parts.get("raw") if isinstance(parts.get("raw"), str) else spec.get("prompt", "")
                entry = library.remember_prompt(spec.get("mode", ""), raw_prompt)
                if entry:
                    BUS.publish("history", entry)
                return self._json({"ids": ids, "history_entry": entry})
            if path == "/api/jobs/cancel":
                ENGINE.cancel(str(data.get("id")))
                return self._json({"ok": True})
            if path == "/api/jobs/retry":
                return self._json({"ids": ENGINE.retry(str(data.get("id")))})
            if path == "/api/jobs/move":
                ENGINE.move(str(data.get("id")), str(data.get("dir")))
                return self._json({"ok": True})
            if path == "/api/jobs/clear":
                ENGINE.clear()
                return self._json({"ok": True})
            if path == "/api/gallery/favorite":
                ENGINE.favorite(str(data.get("path")), bool(data.get("value")))
                return self._json({"ok": True})
            if path == "/api/gallery/trash":
                raw_path = str(data.get("path"))
                p = Path(raw_path)
                known_key = raw_path if ENGINE.is_known_image(raw_path) else (
                    str(p.resolve()) if p.exists() and ENGINE.is_known_image(str(p.resolve())) else ""
                )
                if not known_key:
                    raise ValueError("只能删除画坊生成的作品")
                _trash_path(p, required=True)
                _trash_path(p.with_suffix(".json"), required=False)
                _trash_path(Path(str(p) + ".json"), required=False)
                ENGINE.forget_image(known_key)
                return self._json({"ok": True})
            if path == "/api/reveal":
                p = Path(str(data.get("path")))
                if not allowed_file(p):
                    raise ValueError("文件不可用")
                _open_in_file_manager(p, reveal=True)
                return self._json({"ok": True})
            if path == "/api/open-output":
                _open_in_file_manager(config.OUTPUT_DIR, reveal=False)
                return self._json({"ok": True})
            if path == "/api/library/upsert":
                return self._json(library.upsert(str(data.get("kind")), data.get("item") or {}))
            if path == "/api/library/remove":
                library.remove(str(data.get("kind")), str(data.get("id")))
                return self._json({"ok": True})
            if path == "/api/engine/start":
                return self._json(start_comfy())
            if path == "/api/engine/interrupt":
                ENGINE.comfy.interrupt()
                return self._json({"ok": True})
            if path == "/api/prompt-audit":
                return self._json(workflows.audit_spec(data))
            self.send_error(404)
        except (ValueError, KeyError, TypeError) as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{exc.__class__.__name__}: {exc}"}, 500)

    def _upload(self):
        from PIL import Image, ImageOps
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= config.MAX_UPLOAD:
            raise ValueError("文件过大或为空")
        body = self.rfile.read(n)
        name = Path(urllib.parse.unquote(self.headers.get("X-Filename") or "image.png")).name
        try:
            with Image.open(io.BytesIO(body)) as im:
                im.verify()
            with Image.open(io.BytesIO(body)) as im:
                im = ImageOps.exif_transpose(im)
                w, h = im.size
                if w * h > 64_000_000:
                    raise ValueError
                digest = hashlib.sha1(body).hexdigest()[:16]
                dest = config.UPLOAD_DIR / f"{digest}.png"
                if not dest.exists():
                    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                    if im.mode not in ("RGB", "RGBA"):
                        im = im.convert("RGBA" if "A" in im.mode else "RGB")
                    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
                    try:
                        im.save(tmp, "PNG")
                        os.replace(tmp, dest)
                    except Exception:
                        tmp.unlink(missing_ok=True)
                        raise
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"无法读取图片 {name}") from exc
        self._json({"path": str(dest), "width": w, "height": h, "name": name})


def serve(open_browser: bool = False) -> None:
    global ENGINE
    ENGINE = Engine()
    srv = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    srv.daemon_threads = True
    url = f"http://{config.HOST}:{config.PORT}/"
    print(f"{config.APP_NAME} 已就绪  {url}", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: _open_url(url)).start()
    srv.serve_forever()
