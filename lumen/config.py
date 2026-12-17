"""Central configuration for Lumen Studio.

All paths, model names, and engine endpoints live here and can be overridden
through environment variables so the studio runs cleanly on any machine.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HOME = Path.home()
APP_NAME = "Lumen Studio"
VERSION = "1.1.0"

HOST = os.environ.get("LUMEN_HOST", "127.0.0.1")
PORT = int(os.environ.get("LUMEN_PORT", "8788"))


def _default_dirs() -> tuple[Path, Path, Path, Path]:
    if sys.platform == "darwin":
        return (
            HOME / "Library/Application Support/Lumen",
            HOME / "Library/Caches/Lumen/thumbs",
            HOME / "Pictures/Lumen",
            HOME / "Library/Logs/Lumen",
        )
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local/share"))
    xdg_cache = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache"))
    return (
        xdg_data / "lumen",
        xdg_cache / "lumen/thumbs",
        HOME / "Pictures/Lumen",
        xdg_cache / "lumen/logs",
    )


_DATA, _THUMB, _OUT, _LOG = _default_dirs()

# ---------------------------------------------------------------- storage
DATA_DIR = Path(os.environ.get("LUMEN_DATA", _DATA)).expanduser()
DB_FILE = DATA_DIR / "lumen.sqlite3"
LIBRARY_FILE = DATA_DIR / "library.json"
UPLOAD_DIR = DATA_DIR / "uploads"
THUMB_DIR = Path(os.environ.get("LUMEN_THUMBS", _THUMB)).expanduser()
OUTPUT_DIR = Path(os.environ.get("LUMEN_OUTPUT", _OUT)).expanduser()
LOG_DIR = Path(os.environ.get("LUMEN_LOGS", _LOG)).expanduser()

_PKG_WEB = Path(__file__).resolve().parent / "web"
WEB_DIR = _PKG_WEB if _PKG_WEB.is_dir() else Path(__file__).resolve().parent.parent / "web"
PRESETS_FILE = Path(__file__).resolve().parent / "presets.json"

# ---------------------------------------------------------------- engines
COMFY_URL = os.environ.get("LUMEN_COMFY", "http://127.0.0.1:8190")
COMFY_START = os.environ.get("LUMEN_COMFY_START", "")
COMFY_TMUX = os.environ.get("LUMEN_COMFY_TMUX", "lumen-comfyui")
TMUX = os.environ.get("LUMEN_TMUX", "tmux")

COMFY_INPUT = Path(os.environ.get("LUMEN_COMFY_INPUT", HOME / "ComfyUI/input")).expanduser()
COMFY_OUTPUT = Path(os.environ.get("LUMEN_COMFY_OUTPUT", HOME / "ComfyUI/output")).expanduser()

# xAI Grok Imagine API (read dynamically so tests and runtime env overrides work)
def xai_api_key() -> str:
    return os.environ.get("XAI_API_KEY", "").strip()


def xai_base_url() -> str:
    return os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1").strip()


def xai_image_model() -> str:
    return os.environ.get("XAI_IMAGE_MODEL", "grok-imagine-image-2.0").strip()


# Qwen-Image 2.1 GGUF stack on local ComfyUI (overridable via env vars)
QWEN = {
    "unet": os.environ.get("LUMEN_QWEN_UNET", "qwen_image_2.1_Q4_K_M.gguf"),
    "unet_turbo": os.environ.get("LUMEN_QWEN_UNET_TURBO", "qwen-image-2.1-turbo-Q4_K_M.gguf"),
    "clip": os.environ.get("LUMEN_QWEN_CLIP", "qwen3-vl-8b-Q4_K_M.gguf"),
    "vision_donor": os.environ.get("LUMEN_QWEN_VISION", "qwen3vl_8b_w4a8.safetensors"),
    "vae": os.environ.get("LUMEN_QWEN_VAE", "qwen_image_2.1_vae_bf16.safetensors"),
}

# Purpose-built LoRAs bound to specific local ComfyUI modes.
LORA = {
    "lightning": os.environ.get("LUMEN_LORA_LIGHTNING", "qwen21-lightning-4step.safetensors"),
    "pose_v3": os.environ.get("LUMEN_LORA_POSE_V3", "VNCCS_QI2_PoseStudioV3.safetensors"),
    "pose_v1": os.environ.get("LUMEN_LORA_POSE_V1", "VNCCS_QI2_PoseStudioV1.1.safetensors"),
    "angles": os.environ.get("LUMEN_LORA_ANGLES", "qwen21-multiple-angles-v2-step1500.safetensors"),
    "next_scene": os.environ.get("LUMEN_LORA_NEXT_SCENE", "qwen21-next-scene-step2500.safetensors"),
    "omni": os.environ.get("LUMEN_LORA_OMNI", "chatrlabs-omni-lora-v0.1-bf16.safetensors"),
    "omni_turbo": os.environ.get("LUMEN_LORA_OMNI_TURBO", "chatrlabs-omni-turbo-8step-fp32.safetensors"),
}

UPSCALER = os.environ.get("LUMEN_UPSCALER", "4x-UltraSharp.pth")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MAX_UPLOAD = 64 * 1024 * 1024
JOB_TIMEOUT = 2400


def ensure_dirs() -> None:
    for d in (DATA_DIR, UPLOAD_DIR, THUMB_DIR, OUTPUT_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
