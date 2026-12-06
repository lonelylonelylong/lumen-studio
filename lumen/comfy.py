"""Thin ComfyUI client: HTTP (proxy-free) plus a tiny dependency-free WebSocket
listener that streams step progress and live latent previews."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import random
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from . import config

_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ComfyError(RuntimeError):
    pass


class Comfy:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.client_id = "lumen-" + uuid.uuid4().hex[:12]

    # ------------------------------------------------------------ http
    def _req(self, method: str, path: str, payload=None, *, timeout=30, raw=False, headers=None):
        data = None
        hdrs = dict(headers or {})
        if payload is not None and not isinstance(payload, (bytes, bytearray)):
            data = json.dumps(payload).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif payload is not None:
            data = bytes(payload)
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with _HTTP.open(req, timeout=timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read(4000).decode("utf-8", "replace")
            raise ComfyError(_explain_http(exc.code, detail)) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ComfyError(f"无法连接本地引擎 {self.base}：{getattr(exc, 'reason', exc)}") from exc
        return body if raw else (json.loads(body) if body else {})

    def online(self) -> bool:
        try:
            self._req("GET", "/system_stats", timeout=1.5)
            return True
        except ComfyError:
            return False

    def stats(self) -> dict:
        return self._req("GET", "/system_stats", timeout=2)

    def queue(self) -> dict:
        return self._req("GET", "/queue", timeout=3)

    def history(self, prompt_id: str) -> dict | None:
        data = self._req("GET", f"/history/{prompt_id}", timeout=20)
        return data.get(prompt_id) if data else None

    def models(self, folder: str) -> list[str]:
        try:
            return self._req("GET", f"/models/{folder}", timeout=4)
        except ComfyError:
            return []

    def upload(self, path: Path) -> str:
        path = Path(path)
        if not path.is_file():
            raise ComfyError(f"找不到图片：{path}")
        boundary = "----lumen" + uuid.uuid4().hex
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        # unique remote name so ComfyUI never serves a stale cached file
        remote = f"lumen_{uuid.uuid4().hex[:10]}{path.suffix.lower() or '.png'}"
        body = b"".join([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="image"; filename="{remote}"\r\n'.encode(),
            f"Content-Type: {ctype}\r\n\r\n".encode(),
            path.read_bytes(),
            f"\r\n--{boundary}\r\n".encode(),
            b'Content-Disposition: form-data; name="subfolder"\r\n\r\nlumen\r\n',
            f"--{boundary}--\r\n".encode(),
        ])
        res = self._req("POST", "/upload/image", body, timeout=180,
                        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        name, sub = res.get("name"), res.get("subfolder", "")
        if not name:
            raise ComfyError("引擎没有返回上传文件名")
        return f"{sub}/{name}" if sub else name

    def submit(self, graph: dict, *, preview: bool = True) -> str:
        payload = {"prompt": graph, "client_id": self.client_id}
        if preview:
            payload["extra_data"] = {"preview_method": "latent2rgb"}
        res = self._req("POST", "/prompt", payload, timeout=60)
        if res.get("error"):
            raise ComfyError(_explain_node_errors(res))
        pid = res.get("prompt_id")
        if not pid:
            raise ComfyError("引擎没有返回任务编号")
        return pid

    def interrupt(self, prompt_id: str | None = None) -> None:
        body = {"prompt_id": prompt_id} if prompt_id else {}
        self._req("POST", "/interrupt", body, timeout=5)

    def delete_pending(self, prompt_id: str) -> None:
        self._req("POST", "/queue", {"delete": [prompt_id]}, timeout=5)

    def download(self, image: dict, dest: Path) -> None:
        q = {"filename": image["filename"], "type": image.get("type", "output")}
        if image.get("subfolder"):
            q["subfolder"] = image["subfolder"]
        raw = self._req("GET", "/view?" + urllib.parse.urlencode(q), timeout=180, raw=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(raw)
        tmp.replace(dest)

    def wait(self, prompt_id: str, save_node: str, *, cancelled: Callable[[], bool],
             timeout: int = config.JOB_TIMEOUT) -> list[dict]:
        """Block until the prompt finishes; return the SaveImage outputs."""
        deadline = time.monotonic() + timeout
        missing = None
        while time.monotonic() < deadline:
            if cancelled():
                raise InterruptedError("已取消")
            time.sleep(1.2)
            try:
                entry = self.history(prompt_id)
            except ComfyError:
                continue
            if entry:
                status = entry.get("status") or {}
                msgs = status.get("messages") or []
                if status.get("status_str") == "error":
                    raise ComfyError(_explain_exec_error(msgs))
                if any(m and m[0] == "execution_interrupted" for m in msgs):
                    raise InterruptedError("引擎中断了此任务")
                images = (entry.get("outputs", {}).get(save_node) or {}).get("images") or []
                if images:
                    return images
                if status.get("completed"):
                    raise ComfyError("任务结束但没有输出图像")
                continue
            try:
                q = self.queue()
                ids = {row[1] for k in ("queue_running", "queue_pending") for row in q.get(k, [])}
            except ComfyError:
                continue
            if prompt_id in ids:
                missing = None
                continue
            missing = missing or time.monotonic()
            if time.monotonic() - missing > 12:
                raise ComfyError("任务从引擎队列中消失（可能被手动清除）")
        raise TimeoutError("等待引擎超时")


# ---------------------------------------------------------------- errors
def _explain_http(code: int, detail: str) -> str:
    try:
        data = json.loads(detail)
        return _explain_node_errors(data)
    except ValueError:
        return f"引擎拒绝请求（HTTP {code}）：{detail[:300]}"


def _explain_node_errors(res: dict) -> str:
    err = res.get("error") or {}
    parts = [err.get("message", "工作流无效") if isinstance(err, dict) else str(err)]
    for node_id, info in (res.get("node_errors") or {}).items():
        for e in info.get("errors", [])[:2]:
            parts.append(f"{info.get('class_type', node_id)}: {e.get('details') or e.get('message')}")
    return "；".join(parts)[:600]


def _explain_exec_error(msgs) -> str:
    for m in msgs:
        if m and m[0] == "execution_error":
            d = m[1]
            return f"{d.get('node_type', '节点')} 执行失败：{d.get('exception_message', '').strip()[:400]}"
    return "引擎执行失败"


# ---------------------------------------------------------------- websocket
class Monitor(threading.Thread):
    """Streams ComfyUI events.  `handler(kind, data)` is called for every
    event; binary previews arrive as kind == "preview" with JPEG bytes."""

    def __init__(self, comfy: Comfy, handler: Callable[[str, object], None]):
        super().__init__(daemon=True, name="comfy-monitor")
        self.comfy = comfy
        self.handler = handler
        self.connected = False

    def run(self) -> None:
        while True:
            try:
                self._session()
            except Exception:  # noqa: BLE001 - reconnect on anything
                pass
            self.connected = False
            time.sleep(3)

    def _session(self) -> None:
        u = urllib.parse.urlparse(self.comfy.base)
        port = u.port or (443 if u.scheme == "https" else 80)
        host_hdr = f"{u.hostname}:{u.port}" if u.port else str(u.hostname)
        with socket.create_connection((u.hostname, port), timeout=10) as sock:
            key = base64.b64encode(os.urandom(16)).decode()
            path = f"/ws?clientId={self.comfy.client_id}"
            sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host_hdr}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(1024)
                if not chunk:
                    raise ConnectionError("handshake closed")
                head += chunk
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise ConnectionError("handshake refused")
            buf = head.split(b"\r\n\r\n", 1)[1]
            sock.settimeout(60)
            self.connected = True
            reader = _FrameReader(sock, buf)
            message, opcode = b"", 0
            while True:
                fin, op, payload = reader.frame()
                if op == 0x9:
                    _send_frame(sock, 0xA, payload)
                    continue
                if op == 0x8:
                    return
                if op in (0x1, 0x2):
                    message, opcode = payload, op
                elif op == 0x0:
                    message += payload
                else:
                    continue
                if not fin:
                    continue
                self._dispatch(opcode, message)

    def _dispatch(self, opcode: int, message: bytes) -> None:
        if opcode == 0x1:
            try:
                msg = json.loads(message)
            except ValueError:
                return
            self.handler(msg.get("type", ""), msg.get("data") or {})
            return
        if len(message) < 8:
            return
        event = struct.unpack(">I", message[:4])[0]
        if event == 1:
            self.handler("preview", message[8:])
        elif event == 4:  # preview with metadata
            mlen = struct.unpack(">I", message[4:8])[0]
            self.handler("preview", message[8 + mlen:])


class _FrameReader:
    def __init__(self, sock, buf: bytes):
        self.sock, self.buf = sock, buf

    def _take(self, n: int) -> bytes:
        while len(self.buf) < n:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                _send_frame(self.sock, 0x9, b"")
                continue
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def frame(self):
        b1, b2 = self._take(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._take(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._take(8))[0]
        mask = self._take(4) if b2 & 0x80 else None
        data = self._take(n)
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return bool(fin), op, data


def _send_frame(sock, opcode: int, payload: bytes) -> None:
    mask = os.urandom(4)
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def new_seed() -> int:
    return random.randint(1, 2**31 - 1)
