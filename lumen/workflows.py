"""ComfyUI graph builders.  Each builder is pure: it takes a normalised spec and
an `upload(path) -> remote_name` callable and returns (graph, save_node_id).
"""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Callable

from . import config

Upload = Callable[[Path], str]

# ------------------------------------------------------------------ modes
MODES = {
    "create": {"label": "创作", "desc": "从文字生成全新画面（支持 ComfyUI / xAI Grok）"},
    "edit": {"label": "编辑", "desc": "用自然语言修改图片，可叠加多张参考（支持 ComfyUI / xAI Grok）"},
    "character": {"label": "角色", "desc": "以角色设定图为锚，生成一致的新画面"},
    "pose": {"label": "姿势", "desc": "让主体摆出参考图的姿势与构图"},
    "angle": {"label": "机位", "desc": "绕主体旋转虚拟相机，生成新视角"},
    "scene": {"label": "下一镜", "desc": "延续画面，生成分镜的下一个镜头"},
    "refine": {"label": "快修", "desc": "八步快速微调：保脸精修或改动作"},
    "upscale": {"label": "放大", "desc": "4× 超分后缩放到长边 2560"},
}

GROK_MODES = {"create", "edit", "character", "angle", "scene"}

QUALITY = {
    # name: (t2i steps, edit steps, cfg_t2i, cfg_edit, upscale)
    "draft": dict(steps=4, cfg=1.0, sampler="euler", scheduler="simple", lightning=True),
    "standard": dict(steps_t2i=30, steps_edit=20, cfg_t2i=2.5, cfg_edit=3.0, sampler="er_sde", scheduler="beta"),
    "fine": dict(steps_t2i=40, steps_edit=30, cfg_t2i=2.5, cfg_edit=3.0, sampler="er_sde", scheduler="beta", upscale=True),
}

POSE_PROMPT = (
    "Change the pose of the subject(s) in <image 2> to follow the pose and camera framing in <image 1>. "
    "Preserve the subject(s) from <image 2>, their face, hair, clothing, and background. "
    "Show the full body when shown in <image 1>."
)
TURBO_SIGMAS = "1.0, 0.978453, 0.95418, 0.926626, 0.89508, 0.845148, 0.704534, 0.414568, 0"

AZIMUTHS = ["front view", "front-right view", "front-right quarter view", "right side view",
            "back-right quarter view", "back-right view", "back view", "back-left view",
            "back-left quarter view", "left side view", "front-left quarter view", "front-left view"]
ELEVATIONS = ["eye-level shot", "elevated shot", "high-angle shot", "top-down shot"]


def snap32(v: float) -> int:
    return max(256, min(2048, int(round(v / 32)) * 32))


# ------------------------------------------------------------------ qwen core
def qwen_graph(*, prompt: str, negative: str, images: list[str], seed: int, steps: int, cfg: float,
               sampler: str, scheduler: str, width: int | None = None, height: int | None = None,
               loras: list[tuple[str, float]] = (), cache: bool = True, resolution: int = 1024,
               unet: str | None = None, turbo_sigmas: str | None = None, upscale: bool = False,
               prefix: str = "lumen/out") -> tuple[dict, str]:
    g: dict = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet or config.QWEN["unet"]}},
        "2": {"class_type": "Qwen21HereticVLGGUFLoader",
              "inputs": {"clip_name": config.QWEN["clip"], "vision_donor": config.QWEN["vision_donor"]}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": config.QWEN["vae"]}},
        "4": {"class_type": "TextEncodeQwenImage21", "inputs": {
            "clip": ["2", 0], "vae": ["3", 0], "prompt": prompt,
            "negative_prompt": negative if cfg > 1.0 else "", "resolution": resolution}},
    }
    for i, name in enumerate(images, 1):
        nid = str(20 + i)
        g[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        g["4"]["inputs"][f"images.image_{i}"] = [nid, 0]
    if images and not width:
        latent = ["4", 2]
    else:
        g["5"] = {"class_type": "EmptyLatentImage",
                  "inputs": {"width": width or 1024, "height": height or 1024, "batch_size": 1}}
        latent = ["5", 0]

    model = ["1", 0]
    for i, (name, strength) in enumerate(loras):
        nid = str(40 + i)
        g[nid] = {"class_type": "LoraLoaderModelOnly",
                  "inputs": {"model": model, "lora_name": name, "strength_model": float(strength)}}
        model = [nid, 0]
    if cache:
        g["39"] = {"class_type": "QwenImage21Cache", "inputs": {"model": model, "device": "auto", "dtype": "default"}}
        model = ["39", 0]

    if turbo_sigmas:
        g["13"] = {"class_type": "ManualSigmas", "inputs": {"sigmas": turbo_sigmas}}
        g["14"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}}
        g["6"] = {"class_type": "SamplerCustom", "inputs": {
            "model": model, "positive": ["4", 0], "negative": ["4", 1], "latent_image": latent,
            "cfg": 1.0, "add_noise": True, "noise_seed": seed, "sampler": ["14", 0], "sigmas": ["13", 0]}}
    else:
        g["6"] = {"class_type": "KSampler", "inputs": {
            "model": model, "positive": ["4", 0], "negative": ["4", 1], "latent_image": latent,
            "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": sampler,
            "scheduler": scheduler, "denoise": 1.0}}
    g["7"] = {"class_type": "VAEDecode", "inputs": {"samples": ["6", 0], "vae": ["3", 0]}}
    image = ["7", 0]
    if upscale:
        image = _upscale_nodes(g, image)
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": image, "filename_prefix": prefix}}
    return g, "8"


def _upscale_nodes(g: dict, image: list) -> list:
    g["91"] = {"class_type": "UpscaleModelLoader", "inputs": {"model_name": config.UPSCALER}}
    g["92"] = {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["91", 0], "image": image}}
    g["93"] = {"class_type": "ImageScaleToMaxDimension",
               "inputs": {"image": ["92", 0], "upscale_method": "lanczos", "largest_size": 2560}}
    return ["93", 0]


def _sampling(spec: dict, kind: str) -> dict:
    """kind = 't2i' | 'edit'.  Returns sampler kwargs honouring advanced overrides."""
    q = QUALITY.get(spec.get("quality"), QUALITY["standard"])
    if q.get("lightning"):
        out = dict(steps=q["steps"], cfg=q["cfg"], sampler=q["sampler"], scheduler=q["scheduler"],
                   loras=[(config.LORA["lightning"], 1.0)], cache=False, upscale=False)
    else:
        out = dict(steps=q[f"steps_{kind}"], cfg=q[f"cfg_{kind}"], sampler=q["sampler"],
                   scheduler=q["scheduler"], loras=[], cache=True, upscale=bool(q.get("upscale")))
    adv = spec.get("advanced") or {}
    if adv.get("steps"):
        out["steps"] = int(adv["steps"])
    if adv.get("cfg"):
        out["cfg"] = float(adv["cfg"])
    if "upscale" in spec and spec["upscale"] is not None:
        out["upscale"] = bool(spec["upscale"])
    return out


# ------------------------------------------------------------------ builders
def build(spec: dict, upload: Upload) -> tuple[dict, str]:
    mode = spec["mode"]
    fn = BUILDERS.get(mode)
    if fn is None:
        raise ValueError(f"未知模式：{mode}")
    return fn(spec, upload)


def _canvas(spec: dict) -> tuple[int, int]:
    c = spec.get("canvas") or {}
    return snap32(c.get("w", 1024)), snap32(c.get("h", 1024))


def _create(spec, upload):
    s = _sampling(spec, "t2i")
    w, h = _canvas(spec)
    return qwen_graph(prompt=spec["prompt"], negative=spec.get("negative", ""), images=[], seed=spec["seed"],
                      width=w, height=h, prefix=spec["prefix"], **s)


def _edit(spec, upload):
    refs = [Path(p) for p in spec.get("refs") or []]
    if not refs:
        raise ValueError("编辑模式至少需要一张图片")
    s = _sampling(spec, "edit")
    w = h = None
    if spec.get("canvas_mode") == "custom":
        w, h = _canvas(spec)
    return qwen_graph(prompt=spec["prompt"], negative=spec.get("negative", ""),
                      images=[upload(p) for p in refs[:6]], seed=spec["seed"], width=w, height=h,
                      prefix=spec["prefix"], **s)


CHARACTER_FRAME = (
    "Generate a brand new image in a completely different setting, keeping ONLY the subject's identity "
    "and appearance from <image1>. Completely replace <image1>'s background, location, lighting, and pose.\n"
    "全新场景描述：{prompt}"
)


def character_prompt(spec: dict) -> str:
    return CHARACTER_FRAME.format(prompt=spec.get("prompt", "").strip())


def _character(spec, upload):
    refs = [Path(p) for p in spec.get("refs") or []]
    if not refs:
        raise ValueError("角色模式需要至少一张角色设定图")
    s = _sampling(spec, "edit")
    w, h = _canvas(spec)
    # Smaller reference tokens keep identity while loosening the pull toward
    # the reference's own scene and composition.
    return qwen_graph(prompt=character_prompt(spec), negative=spec.get("negative", ""),
                      images=[upload(p) for p in refs[:6]], seed=spec["seed"], width=w, height=h,
                      resolution=768, prefix=spec["prefix"], **s)


def _pose(spec, upload):
    pose, subject = spec.get("pose_ref"), (spec.get("refs") or [None])[0]
    if not pose or not subject:
        raise ValueError("姿势模式需要「主体图」和「姿势参考」两张图")
    version = config.LORA["pose_v1"] if spec.get("pose_model") == "v1" else config.LORA["pose_v3"]
    prompt = POSE_PROMPT + (" " + spec["prompt"].strip() if spec.get("prompt", "").strip() else "")
    upscale = spec.get("upscale") if spec.get("upscale") is not None else spec.get("quality") == "fine"
    return qwen_graph(prompt=prompt, negative="", images=[upload(Path(pose)), upload(Path(subject))],
                      seed=spec["seed"], steps=int((spec.get("advanced") or {}).get("steps") or 25), cfg=1.0,
                      sampler="euler", scheduler="simple", loras=[(version, 1.0)], cache=True,
                      upscale=bool(upscale), prefix=spec["prefix"])


def angle_prompt(spec: dict) -> str:
    a = spec.get("angle") or {}
    az = AZIMUTHS[int(a.get("azimuth", 0)) % 12]
    el = ELEVATIONS[max(0, min(3, int(a.get("elevation", 0))))]
    head = f"<mva> {az}, {el}" + (" close-up" if a.get("closeup") else "")
    extra = (spec.get("prompt") or "").strip()
    return f"{head}. {extra}" if extra else head


def _angle(spec, upload):
    subject = (spec.get("refs") or [None])[0]
    if not subject:
        raise ValueError("机位模式需要一张主体图")
    s = _sampling(spec, "edit")
    s["loras"] = [(config.LORA["angles"], float(spec.get("lora_strength") or 0.9))] + s["loras"]
    return qwen_graph(prompt=angle_prompt(spec), negative=spec.get("negative", ""),
                      images=[upload(Path(subject))], seed=spec["seed"], prefix=spec["prefix"], **s)


def scene_prompt(spec: dict) -> str:
    text = (spec.get("prompt") or "").strip()
    return text if text.lower().startswith("next scene:") else f"Next Scene: {text}"


def _scene(spec, upload):
    subject = (spec.get("refs") or [None])[0]
    if not subject:
        raise ValueError("下一镜模式需要上一镜的画面")
    s = _sampling(spec, "edit")
    s["loras"] = [(config.LORA["next_scene"], float(spec.get("lora_strength") or 0.8))] + s["loras"]
    return qwen_graph(prompt=scene_prompt(spec), negative=spec.get("negative", ""),
                      images=[upload(Path(subject))], seed=spec["seed"], prefix=spec["prefix"], **s)


def omni_sigmas(width: int, height: int) -> str:
    tokens = (width // 16) * (height // 16)
    mu = 0.5 + (tokens - 256) * (0.9 - 0.5) / (8192 - 256)
    scale = math.exp(mu)
    times = [step / 8 for step in range(8, -1, -1)]
    return ", ".join(f"{scale * t / (1 + (scale - 1) * t):.10f}" for t in times)


def _refine(spec, upload):
    subject = (spec.get("refs") or [None])[0]
    if not subject:
        raise ValueError("快修模式需要一张图片")
    from PIL import Image
    with Image.open(subject) as im:
        w, h = im.size
        if im.getexif().get(274) in (5, 6, 7, 8):
            w, h = h, w
    w, h = max(32, round(w / 32) * 32), max(32, round(h / 32) * 32)
    face = spec.get("refine_kind", "face") == "face"
    return qwen_graph(prompt=spec["prompt"], negative="", images=[upload(Path(subject))], seed=spec["seed"],
                      steps=8, cfg=1.0, sampler="euler", scheduler="simple", resolution=0,
                      loras=[(config.LORA["omni"], 1.0), (config.LORA["omni_turbo"], 1.0)] if face else [],
                      unet=None if face else config.QWEN["unet_turbo"],
                      turbo_sigmas=omni_sigmas(w, h) if face else TURBO_SIGMAS,
                      cache=True, upscale=bool(spec.get("upscale")), prefix=spec["prefix"])


def _upscale(spec, upload):
    src = (spec.get("refs") or [None])[0]
    if not src:
        raise ValueError("放大模式需要一张图片")
    g = {"4": {"class_type": "LoadImage", "inputs": {"image": upload(Path(src))}}}
    image = _upscale_nodes(g, ["4", 0])
    g["8"] = {"class_type": "SaveImage", "inputs": {"images": image, "filename_prefix": spec["prefix"]}}
    return g, "8"


BUILDERS = {
    "create": _create,
    "edit": _edit,
    "character": _character,
    "pose": _pose,
    "angle": _angle,
    "scene": _scene,
    "refine": _refine,
    "upscale": _upscale,
}


def describe(spec: dict) -> str:
    """Prompt as actually sent (for UI preview and metadata)."""
    mode = spec["mode"]
    if mode == "angle":
        return angle_prompt(spec)
    if mode == "character":
        return character_prompt(spec)
    if mode == "scene":
        return scene_prompt(spec)
    if mode == "pose":
        return POSE_PROMPT + (" " + spec.get("prompt", "") if spec.get("prompt") else "")
    return spec.get("prompt", "")


_IMAGE2_RE = re.compile(r"(?i)(?:<image\s*2>|图\s*2|第二张图|第\s*2\s*张)")


def _needs_second_image(prompt: str) -> bool:
    return bool(_IMAGE2_RE.search(prompt or ""))


def _prompt_conflicts(positive: str, negative: str) -> list[dict]:
    if not positive or not negative:
        return []
    pos_tokens = {t.strip().lower() for t in re.split(r"[,，;；\n]+", positive) if len(t.strip()) >= 3}
    neg_tokens = {t.strip().lower() for t in re.split(r"[,，;；\n]+", negative) if len(t.strip()) >= 3}
    overlap = sorted(pos_tokens & neg_tokens)
    if not overlap:
        return []
    sample = ", ".join(overlap[:4])
    return [{"code": "conflict", "message": f"正反向提示词存在重叠词条：{sample}"}]


def audit_spec(spec: dict) -> dict:
    """Audit effective prompt(s), negative(s), stage parameters and input roles."""
    from . import grok

    mode = spec.get("mode") or "create"
    if mode not in MODES:
        raise ValueError(f"未知模式：{mode}")
    refs = list(spec.get("refs") or [])
    quality = spec.get("quality") if spec.get("quality") in QUALITY else "standard"
    engine = "grok" if spec.get("engine") == "grok" and mode in GROK_MODES else "qwen"
    adv = spec.get("advanced") or {}
    stages: list[dict] = []
    issues: list[dict] = []

    eff_prompt = describe({**spec, "mode": mode})
    eff_neg = str(spec.get("negative") or "").strip()

    if engine == "grok":
        qp = grok.quality_params(quality)
        w, h = _canvas(spec)
        params = {
            "engine": f"xAI Grok ({grok.model_name()})",
            "endpoint": "/v1/images/edits" if refs else "/v1/images/generations",
            "resolution": qp["resolution"],
            "quality": qp["quality"],
        }
        if mode in ("create", "character") or (mode == "edit" and spec.get("canvas_mode") == "custom"):
            params["aspect_ratio"] = grok.aspect_ratio_for(w, h)
        eff_neg = ""
        if not grok.configured():
            issues.append({"code": "grok_key", "message": "未检测到 XAI_API_KEY 环境变量，启动服务前请先配置。"})
        if len(refs) > 1:
            issues.append({"code": "grok_single_ref",
                           "message": f"xAI Grok 编辑接口每次仅使用第 1 张参考图，其余 {len(refs) - 1} 张将被忽略。"})
    elif mode == "upscale":
        params = {"model": config.UPSCALER, "largest_size": 2560}
        eff_prompt, eff_neg = "", ""
    elif mode == "refine":
        face = spec.get("refine_kind", "face") == "face"
        params = {"steps": 8, "cfg": 1.0, "sampler": "euler", "scheduler": "manual_sigmas",
                  "loras": [config.LORA["omni"], config.LORA["omni_turbo"]] if face else [config.QWEN["unet_turbo"]],
                  "upscale": bool(spec.get("upscale"))}
        eff_neg = ""
    elif mode == "pose":
        params = {"steps": int(adv.get("steps") or 25), "cfg": 1.0, "sampler": "euler", "scheduler": "simple",
                  "loras": [config.LORA["pose_v1"] if spec.get("pose_model") == "v1" else config.LORA["pose_v3"]],
                  "upscale": bool(spec.get("upscale") if spec.get("upscale") is not None else quality == "fine")}
        eff_neg = ""
    else:
        s = _sampling({**spec, "quality": quality}, "t2i" if mode == "create" else "edit")
        if mode == "angle":
            s["loras"] = [(config.LORA["angles"], float(spec.get("lora_strength") or 0.9))] + s["loras"]
        elif mode == "scene":
            s["loras"] = [(config.LORA["next_scene"], float(spec.get("lora_strength") or 0.8))] + s["loras"]
        if float(s["cfg"]) == 1.0:
            eff_neg = ""
        params = {"steps": s["steps"], "cfg": s["cfg"], "sampler": s["sampler"], "scheduler": s["scheduler"],
                  "loras": [f"{n}@{w}" for n, w in s["loras"]], "upscale": s["upscale"]}

    if mode == "pose":
        roles = [{"image": 1, "role": "姿势参考", "path": spec.get("pose_ref") or ""},
                 {"image": 2, "role": "主体图", "path": refs[0] if refs else ""}]
    else:
        roles = [{"image": i, "role": f"参考图 {i}" if mode in ("edit", "character") else "底图", "path": p}
                 for i, p in enumerate(refs[:6], 1)]

    stages.append({"label": MODES[mode]["label"], "prompt": eff_prompt, "negative": eff_neg,
                   "parameters": params, "input_roles": roles})
    if eff_prompt:
        issues.extend(_prompt_conflicts(eff_prompt, eff_neg))
        has_second = mode == "pose" or (mode in ("edit", "character") and len(refs) >= 2)
        if _needs_second_image(eff_prompt) and not has_second:
            issues.append({"code": "image2", "message": "指令引用了图 2。请添加第 2 张参考图，或修改提示词。"})

    return {"mode": mode, "stages": stages, "issues": issues}


if __name__ == "__main__":  # quick manual check
    demo = {"mode": "create", "prompt": "test", "seed": 1, "prefix": "lumen/t", "canvas": {"w": 1024, "h": 1536}}
    print(json.dumps(build(demo, lambda p: p.name)[0], indent=1)[:800])
