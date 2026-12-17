"""Offline checks: ComfyUI graph builders, prompt audit, and xAI Grok Imagine API adapter."""
import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lumen import config, grok, library, workflows  # noqa: E402
from lumen.engine import normalise  # noqa: E402

FORBIDDEN = ("fusal",)


def refs_ok(graph):
    for nid, node in graph.items():
        for v in node["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                assert v[0] in graph, f"dangling link {nid} -> {v[0]}"


class _FakeResponse:
    def __init__(self, payload: dict, request_id: str = "req-grok-123"):
        self._raw = json.dumps(payload).encode("utf-8")
        self.headers = {"x-request-id": request_id}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class GraphsAndGrok(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.tmp = tempfile.TemporaryDirectory()
        self.img = Path(self.tmp.name) / "a.png"
        Image.new("RGB", (700, 900), "gray").save(self.img)
        self.up = lambda p: f"lumen/{Path(p).name}"

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self, **kw):
        base = {"prompt": "a cat", "seed": 7, "prefix": "lumen/x", "refs": [str(self.img)]}
        base.update(kw)
        return base

    def check(self, g, save):
        refs_ok(g)
        self.assertEqual(g[save]["class_type"], "SaveImage")
        blob = json.dumps(g)
        for word in FORBIDDEN:
            self.assertNotIn(word, blob)

    def test_all_modes(self):
        for mode in workflows.MODES:
            for q in ("draft", "standard", "fine"):
                s = self.spec(mode=mode, quality=q, pose_ref=str(self.img), canvas={"w": 928, "h": 1152},
                              angle={"azimuth": 3, "elevation": 1, "closeup": True})
                g, save = workflows.build(s, self.up)
                self.check(g, save)

    def test_draft_uses_lightning_no_cache(self):
        g, _ = workflows.build(self.spec(mode="create", quality="draft"), self.up)
        names = [n["inputs"].get("lora_name") for n in g.values() if n["class_type"] == "LoraLoaderModelOnly"]
        self.assertEqual(names, [config.LORA["lightning"]])
        self.assertFalse(any(n["class_type"] == "QwenImage21Cache" for n in g.values()))

    def test_fine_upscales(self):
        g, save = workflows.build(self.spec(mode="create", quality="fine"), self.up)
        self.assertEqual(g[save]["inputs"]["images"], ["93", 0])

    def test_edit_multi_ref(self):
        s = self.spec(mode="edit", refs=[str(self.img)] * 3)
        g, _ = workflows.build(s, self.up)
        self.assertIn("images.image_3", g["4"]["inputs"])
        self.assertEqual(g["6"]["inputs"]["latent_image"], ["4", 2])

    def test_angle_prompt(self):
        s = self.spec(mode="angle", angle={"azimuth": 2, "elevation": 2, "closeup": False}, prompt="")
        self.assertEqual(workflows.angle_prompt(s), "<mva> front-right quarter view, high-angle shot")

    def test_scene_prefix(self):
        self.assertTrue(workflows.scene_prompt({"prompt": "pan right"}).startswith("Next Scene: "))

    def test_normalise_rejects_missing(self):
        with self.assertRaises(ValueError):
            normalise({"mode": "edit", "prompt": "x", "refs": ["/nope.png"]})
        with self.assertRaises(ValueError):
            normalise({"mode": "create", "prompt": ""})
        with self.assertRaises(ValueError):
            normalise({"mode": "nonexistent", "prompt": "x"})

    def test_normalise_grok_engine_routing(self):
        self.assertEqual(normalise({"mode": "create", "prompt": "a cat", "engine": "grok"})["engine"], "grok")
        self.assertEqual(normalise({"mode": "edit", "prompt": "fix", "refs": [str(self.img)], "engine": "grok"})["engine"], "grok")
        self.assertEqual(normalise({"mode": "character", "prompt": "walk", "refs": [str(self.img)], "engine": "grok"})["engine"], "grok")
        self.assertEqual(normalise({"mode": "upscale", "refs": [str(self.img)], "engine": "grok"})["engine"], "qwen")

    def test_audit_detects_second_image_and_conflict(self):
        audit = workflows.audit_spec({
            "mode": "edit",
            "prompt": "让图2的人穿上图1的衣服, plastic skin",
            "negative": "plastic skin",
            "refs": [str(self.img)],
        })
        codes = {i["code"] for i in audit["issues"]}
        self.assertIn("image2", codes)
        self.assertIn("conflict", codes)

    def test_audit_grok_spec(self):
        with patch.dict(os.environ, {"XAI_API_KEY": "xai-test-key", "XAI_IMAGE_MODEL": "grok-imagine-image-2.0"}):
            audit = workflows.audit_spec({
                "mode": "create",
                "engine": "grok",
                "prompt": "a matte sage-green ceramic pour-over dripper",
                "canvas": {"w": 1536, "h": 1024},
                "quality": "fine",
            })
        params = audit["stages"][0]["parameters"]
        self.assertIn("grok-imagine-image-2.0", params["engine"])
        self.assertEqual(params["endpoint"], "/v1/images/generations")
        self.assertEqual(params["aspect_ratio"], "3:2")
        self.assertEqual(params["resolution"], "2k")
        self.assertEqual(params["quality"], "medium")
        self.assertEqual(audit["issues"], [])

    def test_grok_aspect_ratio_mapping(self):
        self.assertEqual(grok.aspect_ratio_for(1024, 1024), "1:1")
        self.assertEqual(grok.aspect_ratio_for(1536, 1024), "3:2")
        self.assertEqual(grok.aspect_ratio_for(1024, 1536), "2:3")
        self.assertEqual(grok.aspect_ratio_for(1920, 1080), "16:9")
        self.assertEqual(grok.aspect_ratio_for(928, 1152), "3:4")

    def test_grok_generate_t2i_and_edit_offline(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "navy").save(buf, "PNG")
        b64_img = base64.b64encode(buf.getvalue()).decode("ascii")

        captured = []

        def fake_urlopen(req, timeout=180):
            captured.append((req.full_url, req.get_header("Authorization"), json.loads(req.data.decode("utf-8"))))
            return _FakeResponse({"data": [{"b64_json": b64_img}]})

        out_t2i = Path(self.tmp.name) / "grok_t2i.png"
        out_edit = Path(self.tmp.name) / "grok_edit.png"
        with patch.dict(os.environ, {"XAI_API_KEY": "xai-demo", "XAI_BASE_URL": "https://api.x.ai/v1"}), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res1 = grok.generate(prompt="cyberpunk alley", output=out_t2i, canvas=(1536, 1024), quality="draft")
            res2 = grok.generate(prompt="pencil sketch", output=out_edit, refs=[self.img], quality="fine")

        self.assertTrue(out_t2i.is_file())
        self.assertTrue(out_edit.is_file())
        self.assertEqual(res1["prompt_id"], "req-grok-123")
        self.assertEqual(captured[0][0], "https://api.x.ai/v1/images/generations")
        self.assertEqual(captured[0][1], "Bearer xai-demo")
        self.assertEqual(captured[0][2]["aspect_ratio"], "3:2")
        self.assertEqual(captured[0][2]["resolution"], "1k")
        self.assertEqual(captured[0][2]["quality"], "low")
        self.assertEqual(captured[1][0], "https://api.x.ai/v1/images/edits")
        self.assertTrue(captured[1][2]["image"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(res2["graph"]["endpoint"], "/images/edits")

    def test_library_history_and_concurrent_thumbs(self):
        import concurrent.futures
        from lumen import server

        orig_lib, orig_thumb = config.LIBRARY_FILE, config.THUMB_DIR
        try:
            config.LIBRARY_FILE = Path(self.tmp.name) / "library.json"
            config.THUMB_DIR = Path(self.tmp.name) / "thumbs"
            entry = library.remember_prompt("create", "raw user input")
            self.assertEqual(entry["prompt"], "raw user input")
            self.assertEqual(library.load()["history"][0]["prompt"], "raw user input")

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                paths = list(ex.map(lambda _: server.thumbnail(self.img, 192), range(16)))
            self.assertEqual(len({str(p) for p in paths}), 1)
            self.assertTrue(paths[0].is_file())
        finally:
            config.LIBRARY_FILE, config.THUMB_DIR = orig_lib, orig_thumb

    def test_audit_grok_multi_ref_warns(self):
        with patch.dict(os.environ, {"XAI_API_KEY": "xai-test-key"}):
            audit = workflows.audit_spec({
                "mode": "edit",
                "engine": "grok",
                "prompt": "make it warmer",
                "refs": [str(self.img), str(self.img)],
            })
        codes = {i["code"] for i in audit["issues"]}
        self.assertIn("grok_single_ref", codes)

    def test_grok_error_handling_and_large_ref_resize(self):
        from PIL import Image

        big = Path(self.tmp.name) / "big.png"
        Image.new("RGB", (3000, 1500), "teal").save(big, "PNG")
        uri = grok._encode_data_uri(big)
        self.assertTrue(uri.startswith("data:image/jpeg;base64,"))
        raw = base64.b64decode(uri.split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as resized:
            self.assertLessEqual(max(resized.size), grok.MAX_REF_EDGE)

        out = Path(self.tmp.name) / "fail.png"
        with patch.dict(os.environ, {"XAI_API_KEY": "xai-demo"}):
            with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
                with self.assertRaises(grok.GrokError):
                    grok.generate(prompt="sunset", output=out)

            class _BadJsonResp:
                headers = {}
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def read(self): return b"not-json"

            with patch("urllib.request.urlopen", return_value=_BadJsonResp()):
                with self.assertRaises(grok.GrokError):
                    grok.generate(prompt="sunset", output=out)

            with self.assertRaises(grok.GrokError):
                grok._extract_image_bytes({"data": [{"url": "file:///etc/passwd"}]}, timeout=5)

    def test_bundled_web_and_presets_exist(self):
        self.assertTrue((config.WEB_DIR / "index.html").is_file())
        self.assertTrue(config.PRESETS_FILE.is_file())


if __name__ == "__main__":
    unittest.main()
