# Lumen Studio

[![CI](https://github.com/lonelylonelylong/lumen-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/lonelylonelylong/lumen-studio/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Lightweight dual-engine AI image creation & editing studio supporting both xAI Grok Imagine API and local ComfyUI (Qwen-Image 2.1).**

*本地 + 云端双引擎 AI 作图工作室：开箱即连 **xAI Grok Imagine API**（`grok-imagine-image-2.0`）与本机 **ComfyUI (Qwen-Image 2.1 GGUF)**，纯 Python 标准库（仅需 Pillow 处理图像）+ 原生 ES Modules 前端，零构建、零重型依赖。*

![Lumen Studio Preview](docs/studio-preview.png)

---

## Highlights / 核心特性

- **Dual-Engine Architecture (Cloud + Local)**
  - **xAI Grok Imagine API (`lumen/grok.py`)**: Native stdlib client for `POST /v1/images/generations` and `POST /v1/images/edits` (`grok-imagine-image-2.0`), automatic aspect-ratio mapping (`1:1`, `3:2`, `2:3`, `4:3`, `3:4`, `16:9`, `9:16`), resolution/quality tiers (`1k`/`2k`, `low`/`auto`/`medium`), and automatic reference resizing + base64 data-URI uploads. **No local GPU required!**
  - **Local ComfyUI (`lumen/comfy.py`, `lumen/workflows.py`)**: Pure-function workflow graph builders for Qwen-Image 2.1 GGUF + purpose-built LoRAs, paired with a **zero-dependency RFC 6455 WebSocket listener** for real-time step progress and latent previews.
- **8 Purpose-Built Creative Modes**
  - `Create` (Text-to-Image) · `Edit` (Multi-Reference Editing, up to 6 refs on ComfyUI) · `Character` (Identity-Anchored Scene Generation) · `Pose` (PoseStudio Transfer) · `Angle` (12×4 Virtual Camera Orbit) · `Next Scene` (Storyboard Continuation) · `Refine` (8-Step Omni/Turbo Fast Fix) · `Upscale` (4× UltraSharp to 2560px)
- **Production-Grade Local Queue & Gallery**
  - Transactional SQLite job queue (`lumen/engine.py`) with crash recovery, race-safe cancellation, live Server-Sent Events (SSE), and atomic JSON sidecar metadata per generated image.
- **Zero-Build Frontend**
  - Clean vanilla ES Modules UI (`lumen/web/`) with bilingual camera-language prompt chips, 16 built-in styles + custom style saving, real-time prompt diagnosis (conflict & missing-reference detection), character library, before/after comparison slider, and command palette (`⌘K`).

---

## Quick Start / 快速开始

### Requirements
- Python 3.10+ (macOS / Linux / Windows)
- `Pillow` (`pip install Pillow`)

### Option A: Run with xAI Grok Imagine API (No GPU Needed)

```bash
git clone https://github.com/lonelylonelylong/lumen-studio.git
cd lumen-studio
pip install .

export XAI_API_KEY="your-xai-api-key"
lumen-studio --open
```

Or run directly from source without installing (`pip install Pillow && python3 -m lumen --open`).

Open `http://127.0.0.1:8788/` — when no local ComfyUI is detected and `XAI_API_KEY` is set, Lumen automatically defaults to **xAI Grok Imagine** (`grok-imagine-image-2.0`).

### Option B: Run with Local ComfyUI (Qwen-Image 2.1)

Start your local ComfyUI instance (default `http://127.0.0.1:8190`), then run:

```bash
python3 -m lumen --open
```

You can also use **both** backends simultaneously and switch per job between `Qwen-Image 本地` and `xAI Grok Imagine` directly in the composer.

<details>
<summary>Local ComfyUI Custom Nodes & Model Overrides (click to expand)</summary>

The built-in local workflow graph builders target the **Qwen-Image 2.1 GGUF** stack and use the following ComfyUI node classes:
- `UnetLoaderGGUF` (GGUF UNet loader)
- `Qwen21HereticVLGGUFLoader` / `TextEncodeQwenImage21` / `QwenImage21Cache` (Qwen-Image 2.1 VL encoder & cache nodes)
- Standard ComfyUI nodes (`VAELoader`, `LoraLoaderModelOnly`, `KSampler`, `UpscaleModelLoader`, etc.)

All default model & LoRA filenames in [`lumen/config.py`](lumen/config.py) can be overridden via environment variables (`LUMEN_QWEN_UNET`, `LUMEN_QWEN_UNET_TURBO`, `LUMEN_QWEN_CLIP`, `LUMEN_QWEN_VISION`, `LUMEN_QWEN_VAE`, `LUMEN_LORA_*`, `LUMEN_UPSCALER`).

</details>

---

## 8 Creative Modes / 八种创作模式

| Mode | Chinese | Description | Backends |
| :--- | :--- | :--- | :--- |
| `create` | 创作 | Text-to-image generation with camera-language chips & style presets | xAI Grok / ComfyUI |
| `edit` | 编辑 | Natural-language image editing (1 ref on Grok; up to 6 refs on ComfyUI) | xAI Grok / ComfyUI |
| `character` | 角色 | Character-consistent generation anchored to your Character Library | xAI Grok / ComfyUI |
| `angle` | 机位 | 12 azimuths × 4 elevations virtual camera orbit (`multiple-angles` LoRA) | xAI Grok / ComfyUI |
| `scene` | 下一镜 | Storyboard continuation from previous frame (`next-scene` LoRA) | xAI Grok / ComfyUI |
| `pose` | 姿势 | Transfer reference pose & framing while preserving subject identity | ComfyUI (`PoseStudio`) |
| `refine` | 快修 | 8-step face refinement or quick action adjustment | ComfyUI (`Omni` / `Turbo`) |
| `upscale` | 放大 | 4× UltraSharp super-resolution scaled to 2560px long edge | ComfyUI (`ESRGAN`) |

---

## Configuration / 环境变量配置

All paths, endpoints, and model names are configurable via environment variables (see [`lumen/config.py`](lumen/config.py)):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `XAI_API_KEY` | *(empty)* | xAI API key to enable **Grok Imagine** backend |
| `XAI_BASE_URL` | `https://api.x.ai/v1` | xAI API base URL |
| `XAI_IMAGE_MODEL` | `grok-imagine-image-2.0` | Grok image model ID |
| `LUMEN_HOST` | `127.0.0.1` | Studio HTTP bind address |
| `LUMEN_PORT` | `8788` | Studio HTTP port |
| `LUMEN_COMFY` | `http://127.0.0.1:8190` | Local ComfyUI endpoint |
| `LUMEN_COMFY_START` | *(empty)* | Optional shell script to auto-start ComfyUI in tmux |
| `LUMEN_OUTPUT` | `~/Pictures/Lumen` | Directory where generated PNGs and `.json` sidecars are saved |
| `LUMEN_DATA` | macOS `~/Library/Application Support/Lumen` / Linux `~/.local/share/lumen` | SQLite queue DB, uploads, and character/style library |

---

## Keyboard Shortcuts / 快捷键

`⌘↵` Generate · `⌘K` Command Palette · `⌘V` Paste Reference Image · `1–8` Switch Mode · `S / G / C` Studio / Gallery / Characters · `Q` Toggle Queue · `← →` Browse Filmstrip · `F` Favorite in Lightbox

---

## Project Structure / 项目结构

```text
lumen/
  config.py      Environment-driven paths, endpoints, and model defaults
  grok.py        Stdlib xAI Grok Imagine API client (generations + edits)
  comfy.py       ComfyUI HTTP client + zero-dependency WebSocket progress/preview monitor
  workflows.py   Pure-function ComfyUI graph builders + prompt audit diagnostics
  engine.py      Transactional SQLite queue, worker thread, SSE event bus, gallery index
  library.py     Characters, custom styles, snippets, and prompt history
  server.py      ThreadingHTTPServer JSON API + SSE stream + thumbnail cache
  presets.json   Bilingual lens-language chips, 16 styles, templates, and inspirations
  web/           Zero-build vanilla ES Modules frontend (bundled in wheel)
tests/           Offline workflow, Grok API, and race-condition queue unit tests
bin/lumen        Portable launcher script
docs/            README preview screenshots
.github/         GitHub Actions CI (Python 3.10–3.13)
```

---

## Running Tests / 运行测试

All tests run completely offline without needing a GPU or live API key:

```bash
python3 -m unittest discover -s tests -v
```

---

## License

MIT License — see [LICENSE](LICENSE).
