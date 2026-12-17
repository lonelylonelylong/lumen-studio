"""Persistent job queue, single worker, event bus and gallery index."""
from __future__ import annotations

import base64
import json
import queue
import sqlite3
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config, grok, workflows
from .comfy import Comfy, ComfyError, Monitor, new_seed

ACTIVE = ("queued", "running")
SINGLE_INPUT_MODES = {"pose", "angle", "scene", "refine", "upscale"}


# ------------------------------------------------------------------ events
class Bus:
    def __init__(self):
        self._subs: set[queue.Queue] = set()
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, kind: str, data) -> None:
        msg = (kind, data)
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass


BUS = Bus()


# ------------------------------------------------------------------ store
SCHEMA = """
create table if not exists jobs(
  id text primary key, created real, started real, finished real,
  status text, mode text, spec text, result text, error text,
  progress real default 0, stage text default '', batch text, ord real
);
create table if not exists images(
  path text primary key, job_id text, created real, mode text, prompt text,
  width int, height int, seed int, favorite int default 0, spec text,
  pose_stage text default ''
);
create index if not exists images_created on images(created desc);
"""

NODE_STAGE_BY_CLASS = {
    "UnetLoaderGGUF": "加载扩散模型",
    "UNETLoader": "加载扩散模型",
    "CheckpointLoaderSimple": "加载基础模型",
    "Qwen21HereticVLGGUFLoader": "加载文本编码器",
    "CLIPLoader": "加载文本编码器",
    "DualCLIPLoader": "加载文本编码器",
    "VAELoader": "加载 VAE",
    "LoraLoaderModelOnly": "加载 LoRA",
    "LoraLoader": "加载 LoRA",
    "LoadImage": "加载参考图",
    "TextEncodeQwenImage21": "理解提示词与参考图",
    "CLIPTextEncode": "理解提示词",
    "KSampler": "开始采样",
    "SamplerCustom": "开始采样",
    "KSamplerAdvanced": "开始采样",
    "VAEDecode": "解码图像",
    "UpscaleModelLoader": "加载超分模型",
    "ImageUpscaleWithModel": "超分放大",
    "ImageScaleToMaxDimension": "缩放到目标尺寸",
    "SaveImage": "保存",
}


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("pragma table_info(images)").fetchall()}
        if "pose_stage" not in cols:
            self.db.execute("alter table images add column pose_stage text default ''")
        self.db.commit()

    @contextmanager
    def tx(self):
        with self._lock:
            try:
                yield self.db
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    def q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self.db.execute(sql, args).fetchall()


def job_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["spec"] = json.loads(d["spec"] or "{}")
    d["result"] = json.loads(d["result"] or "null")
    return d


def image_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["spec"] = json.loads(d["spec"] or "{}")
    d["favorite"] = bool(d["favorite"])
    if not d.get("pose_stage"):
        d.pop("pose_stage", None)
    return d


# ------------------------------------------------------------------ engine
class Engine:
    def __init__(self):
        config.ensure_dirs()
        self.store = Store(config.DB_FILE)
        self.comfy = Comfy(config.COMFY_URL)
        self.wake = threading.Event()
        self.current: dict | None = None
        self.current_prompt: str | None = None
        self.current_graph: dict | None = None
        self.current_engine: str = "qwen"
        self._stage_range: tuple[float, float] | None = None
        self._stage_prefix: str = ""
        self.cancel_flags: set[str] = set()
        self._last_preview = 0.0
        self._recover()
        self.monitor = Monitor(self.comfy, self._on_comfy)
        self.monitor.start()
        threading.Thread(target=self._worker, daemon=True, name="lumen-worker").start()

    # -------------------------------------------------------------- api
    def enqueue(self, spec: dict, count: int = 1, seed_mode: str = "random") -> list[str]:
        spec = normalise(spec)
        count = max(1, min(16, int(count)))
        batch = uuid.uuid4().hex[:8]
        base_seed = spec.get("seed") or new_seed()
        if spec["mode"] in SINGLE_INPUT_MODES and len(spec.get("refs") or []) > 1:
            unit_specs = [{**spec, "refs": [r]} for r in spec["refs"]]
        else:
            unit_specs = [spec]
        ids = []
        now = time.time()
        seq = 0
        with self.store.tx() as db:
            for unit in unit_specs:
                for i in range(count):
                    s = dict(unit)
                    if seed_mode == "fixed":
                        s["seed"] = base_seed
                    elif seed_mode == "step":
                        s["seed"] = base_seed + seq
                    else:
                        s["seed"] = base_seed if (seq == 0 and unit.get("seed")) else new_seed()
                    jid = uuid.uuid4().hex[:12]
                    db.execute("insert into jobs(id, created, status, mode, spec, batch, ord) values(?,?,?,?,?,?,?)",
                               (jid, now + seq * 1e-3, "queued", s["mode"], json.dumps(s, ensure_ascii=False),
                                batch, now + seq * 1e-3))
                    ids.append(jid)
                    seq += 1
        for jid in ids:
            self._emit(jid)
        self.wake.set()
        return ids

    def cancel(self, jid: str) -> None:
        # Serialize with the worker's claim and final commit. Never act on a
        # status read before another thread changed queued -> running.
        with self.store.tx() as db:
            row = db.execute("select status from jobs where id=?", (jid,)).fetchone()
            if not row:
                raise ValueError("任务不存在")
            if row["status"] == "queued":
                db.execute("update jobs set status='cancelled', finished=?, stage='已取消' where id=?",
                           (time.time(), jid))
            elif row["status"] == "running":
                self.cancel_flags.add(jid)
                db.execute("update jobs set stage='取消中（等待引擎返回）' where id=?", (jid,))
        # A shared engine's global interrupt can kill another client's prompt.
        # The graph owner removes its own pending prompt; running work drains.
        self._emit(jid)

    def retry(self, jid: str) -> list[str]:
        rows = self.store.q("select spec from jobs where id=?", (jid,))
        if not rows:
            raise ValueError("任务不存在")
        spec = json.loads(rows[0]["spec"])
        return self.enqueue(spec, 1, "fixed")

    def move(self, jid: str, direction: str) -> None:
        rows = self.store.q("select id, ord from jobs where status='queued' order by ord")
        ids = [r["id"] for r in rows]
        if jid not in ids:
            return
        i = ids.index(jid)
        if direction == "top":
            new = rows[0]["ord"] - 1
        elif direction == "up" and i > 0:
            new = rows[i - 1]["ord"] - 1e-4
        elif direction == "down" and i < len(ids) - 1:
            new = rows[i + 1]["ord"] + 1e-4
        else:
            return
        self._update(jid, ord=new)

    def clear(self) -> None:
        with self.store.tx() as db:
            db.execute("delete from jobs where status not in ('queued','running')")
        BUS.publish("jobs_reset", None)

    def jobs(self, limit: int = 80) -> list[dict]:
        rows = self.store.q(
            "select * from jobs order by case when status in ('queued','running') then 0 else 1 end, "
            "case when status='queued' then ord else -created end limit ?", (limit,))
        return [job_dict(r) for r in rows]

    def gallery(self, offset=0, limit=60, mode="", fav=False, q="") -> dict:
        where, args = ["1=1"], []
        if mode:
            where.append("mode=?"); args.append(mode)
        if fav:
            where.append("favorite=1")
        if q:
            where.append("prompt like ?"); args.append(f"%{q}%")
        sql = " and ".join(where)
        total = self.store.q(f"select count(*) c from images where {sql}", args)[0]["c"]
        rows = self.store.q(f"select * from images where {sql} order by created desc limit ? offset ?",
                            (*args, limit, offset))
        items = [image_dict(r) for r in rows]
        return {"items": items, "total": total, "offset": offset}

    def favorite(self, path: str, value: bool) -> None:
        with self.store.tx() as db:
            db.execute("update images set favorite=? where path=?", (1 if value else 0, path))
        BUS.publish("image_update", {"path": path, "favorite": value})

    def forget_image(self, path: str) -> None:
        with self.store.tx() as db:
            db.execute("delete from images where path=?", (path,))
        BUS.publish("image_removed", {"path": path})

    def is_known_image(self, path: str) -> bool:
        return bool(self.store.q("select 1 from images where path=?", (path,)))

    # -------------------------------------------------------------- internals
    def _recover(self) -> None:
        with self.store.tx() as db:
            db.execute("update jobs set status='interrupted', error='画坊在执行期间退出', finished=? "
                       "where status='running'", (time.time(),))

    def _update(self, jid: str, **fields) -> None:
        if not fields:
            return
        for k in ("result", "spec"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.store.tx() as db:
            db.execute(f"update jobs set {cols} where id=?", (*fields.values(), jid))
        self._emit(jid)

    def _emit(self, jid: str) -> None:
        rows = self.store.q("select * from jobs where id=?", (jid,))
        if rows:
            BUS.publish("job", job_dict(rows[0]))

    def _next(self) -> str | None:
        rows = self.store.q("select id from jobs where status='queued' order by ord limit 1")
        return rows[0]["id"] if rows else None

    @staticmethod
    def _is_grok_spec(spec: dict) -> bool:
        return spec.get("engine") == "grok" and spec.get("mode") in workflows.GROK_MODES

    def _dispatch_next(self, wait_offline: bool = True) -> str | None:
        jid = self._next()
        if not jid:
            return None
        rows = self.store.q("select spec from jobs where id=? and status='queued'", (jid,))
        if not rows:
            return None
        spec = json.loads(rows[0]["spec"])
        if not self._is_grok_spec(spec) and not self.comfy.online():
            BUS.publish("engine", {"online": False})
            if wait_offline:
                time.sleep(4)
            return None
        self._run(jid)
        return jid

    def _worker(self) -> None:
        while True:
            jid = self._next()
            if not jid:
                self.wake.wait(5)
                self.wake.clear()
                continue
            self._dispatch_next(wait_offline=True)

    def _run(self, jid: str) -> None:
        with self.store.tx() as db:
            row = db.execute("select * from jobs where id=? and status='queued'", (jid,)).fetchone()
            if not row or jid in self.cancel_flags:
                return
            cur = db.execute("update jobs set status='running', started=?, progress=0, stage='准备中' "
                             "where id=? and status='queued'", (time.time(), jid))
            if cur.rowcount == 0:
                return
        spec = json.loads(row["spec"])
        self.current = {"id": jid}
        self.current_engine = "grok" if self._is_grok_spec(spec) else "qwen"
        self._emit(jid)
        try:
            if jid in self.cancel_flags:
                raise InterruptedError("已取消")
            out = self._execute(jid, spec)
            result = self._finish(jid, spec, out)
            self._emit(jid)
            BUS.publish("image", result)
        except InterruptedError as exc:
            self._update(jid, status="cancelled", finished=time.time(), error=str(exc), stage="已取消")
        except Exception as exc:  # noqa: BLE001 - surface every failure to the UI
            self._update(jid, status="failed", finished=time.time(), error=friendly(exc), stage="失败")
        finally:
            self.cancel_flags.discard(jid)
            self.current = None
            self.current_prompt = None
            self.current_graph = None
            self.current_engine = "qwen"
            self._stage_range = None
            self._stage_prefix = ""

    def _output_path(self, spec: dict) -> Path:
        day = config.OUTPUT_DIR / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        stem = f"{spec['mode']}_{time.strftime('%H%M%S')}_{spec['seed']}"
        p, i = day / f"{stem}.png", 2
        while p.exists():
            p, i = day / f"{stem}_{i}.png", i + 1
        return p

    def _run_graph(self, jid: str, graph: dict, save: str, out: Path, cancelled) -> str:
        if cancelled():
            raise InterruptedError("已取消")
        self.current_graph = graph
        pid = None
        try:
            with _media_lock():
                if cancelled():
                    raise InterruptedError("已取消")
                pid = self.comfy.submit(graph)
                self.current_prompt = pid
                self._update(jid, stage=f"{self._stage_prefix}排队中")
                images = self.comfy.wait(pid, save, cancelled=cancelled)
            if cancelled():
                raise InterruptedError("已取消")
            self.comfy.download(images[0], out)
            if cancelled():
                out.unlink(missing_ok=True)
                raise InterruptedError("已取消")
            return pid
        finally:
            if pid and cancelled():
                try:
                    self.comfy.delete_pending(pid)
                except ComfyError:
                    pass
            self.current_prompt = None
            self.current_graph = None

    def _execute(self, jid: str, spec: dict) -> dict:
        out = self._output_path(spec)
        cancelled = lambda: jid in self.cancel_flags  # noqa: E731
        if spec.get("engine") == "grok" and spec["mode"] in workflows.GROK_MODES:
            return self._execute_grok(jid, spec, out, cancelled)
        spec = dict(spec, prefix=f"lumen/{jid}")
        self._update(jid, stage="上传素材")
        graph, save = workflows.build(spec, self.comfy.upload)
        pid = self._run_graph(jid, graph, save, out, cancelled)
        return {"path": out, "graph": graph, "prompt_id": pid}

    def _execute_grok(self, jid: str, spec: dict, out: Path, cancelled) -> dict:
        if cancelled():
            raise InterruptedError("已取消")
        prompt = workflows.describe(spec)
        refs = [Path(p) for p in (spec.get("refs") or [])]
        canvas = None
        if spec["mode"] in ("create", "character") or (spec["mode"] == "edit" and spec.get("canvas_mode") == "custom"):
            canvas = workflows._canvas(spec)

        def on_prog(frac: float, stage: str) -> None:
            if not cancelled():
                self._update(jid, stage=stage[:60], progress=frac)

        return grok.generate(
            prompt=prompt,
            output=out,
            refs=refs,
            canvas=canvas,
            quality=spec.get("quality", "standard"),
            cancelled=cancelled,
            on_progress=on_prog,
        )

    def _finish(self, jid: str, spec: dict, out: dict) -> dict:
        from PIL import Image
        path: Path = out["path"]
        with Image.open(path) as im:
            w, h = im.size
        now = time.time()
        pose_stage = out.get("pose_stage") or ""
        meta = {"app": config.APP_NAME, "version": config.VERSION, "job": jid, "spec": spec,
                "sent_prompt": workflows.describe(spec), "prompt_id": out["prompt_id"],
                "pose_stage": pose_stage or None,
                "width": w, "height": h, "created": now, "workflow": out["graph"]}
        side = path.with_suffix(".json")
        tmp = side.with_suffix(".json.part")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(side)
        res = {"path": str(path), "width": w, "height": h, "mode": spec["mode"], "seed": spec["seed"],
               "job_id": jid, "prompt": spec.get("prompt", ""), "spec": spec, "favorite": False,
               "created": now}
        if pose_stage:
            res["pose_stage"] = pose_stage
        # Gallery insertion and terminal job state must survive or roll back
        # together. Files precede this commit; a crash may leave an orphan file,
        # but never a committed gallery row with an unfinished job.
        with self.store.tx() as db:
            if jid in self.cancel_flags:
                raise InterruptedError("已取消")
            db.execute("insert or replace into images(path, job_id, created, mode, prompt, width, height, seed, spec, pose_stage)"
                       " values(?,?,?,?,?,?,?,?,?,?)",
                       (str(path), jid, now, spec["mode"], spec.get("prompt", ""), w, h, spec["seed"],
                        json.dumps(spec, ensure_ascii=False), pose_stage))
            db.execute("update jobs set status='done', finished=?, progress=1, stage='完成', result=? where id=?",
                       (now, json.dumps(res, ensure_ascii=False), jid))
        return res

    # -------------------------------------------------------------- comfy ws
    def _on_comfy(self, kind: str, data) -> None:
        cur = self.current
        if kind == "status":
            info = (data.get("status") or {}).get("exec_info") or {}
            BUS.publish("engine", {"online": True, "queue": info.get("queue_remaining", 0)})
            return
        if not cur:
            return
        jid = cur["id"]
        if kind == "preview":
            now = time.monotonic()
            if now - self._last_preview < 0.35:
                return
            self._last_preview = now
            BUS.publish("preview", {"id": jid, "src": "data:image/jpeg;base64," + base64.b64encode(data).decode()})
        elif kind == "progress" and data.get("prompt_id") in (None, self.current_prompt):
            v, m = data.get("value", 0), max(1, data.get("max", 1))
            frac = v / m
            if self._stage_range:
                lo, hi = self._stage_range
                frac = lo + (hi - lo) * frac
            BUS.publish("progress", {"id": jid, "value": v, "max": m})
            self._set_progress(jid, frac, f"{self._stage_prefix}采样 {v}/{m}")
        elif kind == "execution_start" and data.get("prompt_id") == self.current_prompt:
            lo = self._stage_range[0] if self._stage_range else 0.02
            self._set_progress(jid, lo, f"{self._stage_prefix}加载模型")
        elif kind == "executing" and data.get("prompt_id") == self.current_prompt and data.get("node"):
            node = str(data["node"])
            cls = (self.current_graph or {}).get(node, {}).get("class_type", "")
            label = NODE_STAGE_BY_CLASS.get(cls)
            if label:
                self._set_progress(jid, None, f"{self._stage_prefix}{label}")

    def _set_progress(self, jid: str, value, stage: str) -> None:
        fields = {"stage": stage}
        if value is not None:
            fields["progress"] = round(float(value), 3)
        with self.store.tx() as db:
            cols = ", ".join(f"{k}=?" for k in fields)
            db.execute(f"update jobs set {cols} where id=?", (*fields.values(), jid))
        BUS.publish("stage", {"id": jid, **fields})


# ------------------------------------------------------------------ helpers
def normalise(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("参数格式错误")
    mode = spec.get("mode")
    if mode not in workflows.MODES:
        raise ValueError("未知模式")
    out = {k: v for k, v in spec.items() if k in {
        "mode", "engine", "prompt", "negative", "seed", "quality", "canvas", "canvas_mode", "refs",
        "pose_ref", "pose_model", "angle", "lora_strength", "refine_kind", "upscale",
        "advanced", "parts", "style", "character", "title"}}
    out["prompt"] = str(out.get("prompt") or "").strip()
    out["negative"] = str(out.get("negative") or "").strip()
    out["quality"] = out.get("quality") if out.get("quality") in workflows.QUALITY else "standard"
    out["engine"] = "grok" if out.get("engine") == "grok" and mode in workflows.GROK_MODES else "qwen"
    seed = out.get("seed")
    out["seed"] = int(seed) if str(seed or "").strip().isdigit() and int(seed) > 0 else None
    refs = []
    for p in out.get("refs") or []:
        path = Path(str(p)).expanduser()
        if not path.is_file() or path.suffix.lower() not in config.IMAGE_EXTS:
            raise ValueError(f"图片不存在：{path.name}")
        refs.append(str(path))
    out["refs"] = refs
    if out.get("pose_ref"):
        pr = Path(str(out["pose_ref"])).expanduser()
        if not pr.is_file():
            raise ValueError("姿势参考图不存在")
        out["pose_ref"] = str(pr)
    needs_prompt = mode in ("create", "edit", "character", "scene", "refine")
    if needs_prompt and not out["prompt"]:
        raise ValueError("请先写下提示词")
    return out


def friendly(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    if "Connection refused" in text or "无法连接" in text:
        return "本地 ComfyUI 未运行：请先启动 ComfyUI，或在高级设置中切换为 xAI Grok 引擎"
    if "out of memory" in text.lower() or "MPS backend out of memory" in text:
        return "显存/内存不足：尝试降低画幅、使用草图质量，或切换至 xAI Grok 云端引擎"
    return text[:600]


@contextmanager
def _media_lock():
    """Hook for optional external GPU/media lock coordination."""
    yield
