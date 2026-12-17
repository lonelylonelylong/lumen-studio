"""xAI Grok Imagine API client using Python's standard library.

Supports both text-to-image (`/v1/images/generations`) and image editing
(`/v1/images/edits`) with `grok-imagine-image-2.0` (or any compatible model
configured via `XAI_IMAGE_MODEL`).
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from . import config

MAX_REF_BYTES = 4 * 1024 * 1024
MAX_REF_EDGE = 2048

SUPPORTED_RATIOS: list[tuple[str, float]] = [
    ("1:1", 1.0),
    ("4:3", 4 / 3),
    ("3:4", 3 / 4),
    ("3:2", 3 / 2),
    ("2:3", 2 / 3),
    ("16:9", 16 / 9),
    ("9:16", 9 / 16),
]

QUALITY_MAP: dict[str, dict[str, str]] = {
    "draft": {"resolution": "1k", "quality": "low"},
    "standard": {"resolution": "2k", "quality": "auto"},
    "fine": {"resolution": "2k", "quality": "medium"},
}


class GrokError(RuntimeError):
    """Error returned by the xAI Grok Imagine API."""


def api_key() -> str:
    return config.xai_api_key()


def base_url() -> str:
    return config.xai_base_url().rstrip("/")


def model_name() -> str:
    return config.xai_image_model()


def configured() -> bool:
    return bool(api_key())


def status() -> dict:
    return {
        "configured": configured(),
        "model": model_name(),
        "base_url": base_url(),
    }


def aspect_ratio_for(width: int, height: int) -> str:
    """Map an arbitrary canvas size to the closest supported Grok aspect ratio."""
    if width <= 0 or height <= 0:
        return "1:1"
    ratio = width / height
    best_label, _ = min(SUPPORTED_RATIOS, key=lambda item: abs(item[1] - ratio))
    return best_label


def quality_params(quality: str) -> dict[str, str]:
    return dict(QUALITY_MAP.get(quality, QUALITY_MAP["standard"]))


def _encode_data_uri(path: Path) -> str:
    raw = path.read_bytes()
    mime, _ = mimetypes.guess_type(path.name)
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(raw)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            if len(raw) > MAX_REF_BYTES or max(w, h) > MAX_REF_EDGE:
                im.thumbnail((MAX_REF_EDGE, MAX_REF_EDGE))
                buf = io.BytesIO()
                has_alpha = "A" in im.mode
                if has_alpha:
                    im.save(buf, "PNG", optimize=True)
                    mime = "image/png"
                else:
                    if im.mode != "RGB":
                        im = im.convert("RGB")
                    im.save(buf, "JPEG", quality=90, optimize=True)
                    mime = "image/jpeg"
                raw = buf.getvalue()
    except Exception:  # noqa: BLE001 - fall back to original bytes if Pillow fails
        pass
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _build_request_payload(
    *,
    prompt: str,
    refs: list[Path],
    canvas: tuple[int, int] | None,
    quality: str,
) -> tuple[str, dict]:
    qp = quality_params(quality)
    payload: dict = {
        "model": model_name(),
        "prompt": prompt,
        "response_format": "b64_json",
        "resolution": qp["resolution"],
    }
    if "2.0" in model_name():
        payload["quality"] = qp["quality"]
    if canvas:
        payload["aspect_ratio"] = aspect_ratio_for(canvas[0], canvas[1])
    if refs:
        payload["image"] = {
            "url": _encode_data_uri(refs[0]),
            "type": "image_url",
        }
        return "/images/edits", payload
    return "/images/generations", payload


def _explain_http_error(exc: urllib.error.HTTPError) -> str:
    raw = ""
    try:
        raw = exc.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        pass
    detail = raw.strip()
    try:
        parsed = json.loads(raw)
        err = parsed.get("error")
        if isinstance(err, dict):
            detail = err.get("message") or detail
        elif isinstance(err, str):
            detail = err
    except ValueError:
        pass
    if exc.code == 401:
        return "xAI API Key 无效或已过期，请检查 XAI_API_KEY 环境变量"
    if exc.code == 403:
        return f"xAI API 权限不足（403）：{detail[:200]}"
    if exc.code == 429:
        return f"xAI API 触发限流（429），请稍后重试：{detail[:200]}"
    return f"xAI API 请求失败（HTTP {exc.code}）：{detail[:260]}"


def _extract_image_bytes(data: dict, timeout: int) -> bytes:
    items = data.get("data") or []
    if not items or not isinstance(items[0], dict):
        raise GrokError("xAI API 未返回图像数据")
    first = items[0]
    if first.get("b64_json"):
        try:
            return base64.b64decode(first["b64_json"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise GrokError("xAI API 返回的图像 Base64 数据损坏") from exc
    if first.get("url"):
        img_url = str(first["url"])
        if urllib.parse.urlparse(img_url).scheme not in ("https", "http"):
            raise GrokError("xAI API 返回了不受支持的图像地址协议")
        req = urllib.request.Request(img_url, headers={"User-Agent": f"LumenStudio/{config.VERSION}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise GrokError(f"下载 Grok 生成图像失败（HTTP {exc.code}）") from exc
        except urllib.error.URLError as exc:
            raise GrokError(f"下载 Grok 生成图像失败：{exc.reason}") from exc
        except TimeoutError as exc:
            raise GrokError("下载 Grok 生成图像超时，请稍后重试") from exc
    raise GrokError("xAI API 返回格式无法解析（缺少 b64_json 或 url）")


def generate(
    *,
    prompt: str,
    output: Path,
    refs: list[Path] | None = None,
    canvas: tuple[int, int] | None = None,
    quality: str = "standard",
    cancelled: Callable[[], bool] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    timeout: int = 180,
) -> dict:
    """Generate or edit an image via the xAI Grok Imagine API and save to `output`."""
    key = api_key()
    if not key:
        raise GrokError("未配置 XAI_API_KEY，请在启动前设置环境变量 XAI_API_KEY")
    if cancelled and cancelled():
        raise InterruptedError("已取消")

    ref_list = list(refs or [])
    endpoint, payload = _build_request_payload(
        prompt=prompt,
        refs=ref_list,
        canvas=canvas,
        quality=quality,
    )
    url = base_url() + endpoint
    if on_progress:
        label = "Grok Imagine 编辑中" if ref_list else "Grok Imagine 生成中"
        on_progress(0.15, f"{label} ({model_name()})")

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
            "User-Agent": f"LumenStudio/{config.VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            request_id = resp.headers.get("x-request-id") or ""
    except urllib.error.HTTPError as exc:
        raise GrokError(_explain_http_error(exc)) from exc
    except urllib.error.URLError as exc:
        raise GrokError(f"无法连接 xAI API ({base_url()})：{exc.reason}") from exc
    except TimeoutError as exc:
        raise GrokError("xAI API 请求超时，请稍后重试") from exc

    if cancelled and cancelled():
        raise InterruptedError("已取消")

    if on_progress:
        on_progress(0.85, "保存 Grok 生成结果")

    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise GrokError("xAI API 返回了非 JSON 响应") from exc
    if not isinstance(parsed, dict):
        raise GrokError("xAI API 返回格式异常")
    img_bytes = _extract_image_bytes(parsed, timeout=timeout)

    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_suffix(output.suffix + ".part")
    part.write_bytes(img_bytes)
    if cancelled and cancelled():
        part.unlink(missing_ok=True)
        raise InterruptedError("已取消")
    part.replace(output)

    meta_payload = {k: v for k, v in payload.items() if k != "image"}
    if ref_list:
        meta_payload["ref_count"] = len(ref_list)
    return {
        "path": output,
        "prompt_id": request_id or f"grok:{model_name()}",
        "graph": {"backend": "xai-grok", "endpoint": endpoint, "request": meta_payload},
    }
