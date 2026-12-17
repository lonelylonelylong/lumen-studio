"""Queue-only regression: no Engine(), network, real images or external modules.

Optional LUMEN_QUEUE_BASELINE points at an original engine.py for reproduction.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lumen import engine as engine_module
from lumen import comfy as comfy_module

if os.environ.get("LUMEN_QUEUE_BASELINE"):
    loader = importlib.util.spec_from_file_location("lumen._queue_baseline", os.environ["LUMEN_QUEUE_BASELINE"])
    engine_module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(engine_module)

Engine, Store = engine_module.Engine, engine_module.Store


class ProcessExit(BaseException):
    pass


class QueueOffline(unittest.TestCase):
    if not hasattr(unittest.TestCase, "enterContext"):
        def enterContext(self, cm):  # Python 3.10 compatibility
            res = cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)
            return res

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.enterContext(patch.object(sys, "path", list(sys.path)))
        for name in ("OUTPUT_DIR", "DATA_DIR", "UPLOAD_DIR", "THUMB_DIR", "LOG_DIR", "HOME"):
            self.enterContext(patch.object(engine_module.config, name, self.root / name))
        self.enterContext(patch.object(engine_module.config, "DB_FILE", self.root / "unused.sqlite3"))
        self.enterContext(patch.object(comfy_module._HTTP, "open", side_effect=AssertionError("HTTP forbidden")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("socket forbidden")))
        self.enterContext(patch.object(engine_module, "_media_lock", nullcontext))
        self.enterContext(patch.object(Engine, "__init__", side_effect=AssertionError("Engine() forbidden")))
        self.enterContext(patch.object(engine_module, "BUS", engine_module.Bus()))
        # Fake decoder only exposes dimensions; no raster is generated or read.
        image = Mock()
        image.open.return_value.__enter__ = Mock(return_value=types.SimpleNamespace(size=(32, 24)))
        image.open.return_value.__exit__ = Mock(return_value=False)
        self.enterContext(patch.dict(sys.modules, {"PIL": types.SimpleNamespace(Image=image)}))
        self.enterContext(patch.object(engine_module.workflows, "describe", return_value="offline fixture"))
        self.e = Engine.__new__(Engine)
        self.e.store = Store(self.root / "queue.sqlite3")
        self.addCleanup(self.e.store.db.close)
        self.e.comfy = Mock()
        self.e.wake = threading.Event()
        self.e.cancel_flags = set()
        self.e.current = self.e.current_prompt = self.e.current_graph = None
        self.e.current_engine = "qwen"
        self.e._stage_range = None
        self.e._stage_prefix = ""
        self.e._last_preview = 0
        self.events = engine_module.BUS.subscribe()
        self.spec = {"mode": "create", "prompt": "offline fixture", "seed": 37}

    def enqueue(self, count=1, **extra):
        return self.e.enqueue({**self.spec, **extra}, count, "fixed")

    def job(self, jid):
        return engine_module.job_dict(self.e.store.q("select * from jobs where id=?", (jid,))[0])

    def output(self, jid):
        path = self.root / (jid + ".png")
        path.write_bytes(b"opaque offline placeholder, not an image")
        return {"path": path, "graph": {}, "prompt_id": "own-prompt"}

    def mark_running(self, jid, engine="qwen"):
        self.e._update(jid, status="running")
        self.e.current = {"id": jid}
        self.e.current_engine = engine
        self.e.current_prompt = "own-prompt"

    def test_cancel_before_claim_never_executes(self):
        jid = self.enqueue()[0]
        self.e.cancel(jid)
        self.e._execute = Mock(side_effect=AssertionError("cancelled job executed"))
        self.e._run(jid)
        self.e._execute.assert_not_called()
        self.assertEqual(self.job(jid)["status"], "cancelled")

    def test_cancel_stale_queued_read_cannot_lose_to_worker(self):
        jid = self.enqueue()[0]
        entered, release = threading.Event(), threading.Event()
        original_q = self.e.store.q
        workers = []

        def execute(*_):
            entered.set()
            if not release.wait(3):
                raise AssertionError("test worker timed out")
            if jid in self.e.cancel_flags:
                raise InterruptedError("cancelled")
            return self.output(jid)

        def stale_read(sql, args=()):
            rows = original_q(sql, args)
            if sql == "select status from jobs where id=?":
                worker = threading.Thread(target=self.e._run, args=(jid,))
                workers.append(worker)
                worker.start()
                self.assertTrue(entered.wait(3))
            return rows

        self.e._execute = execute
        try:
            with patch.object(self.e.store, "q", side_effect=stale_read):
                self.e.cancel(jid)
        finally:
            release.set()
            for worker in workers:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        # Fixed implementation cancels under tx before a worker can claim it.
        self.e._run(jid)
        self.assertEqual(self.job(jid)["status"], "cancelled")
        self.assertEqual(self.e.store.q("select * from images"), [])

    def test_cancel_after_claim_before_execute(self):
        jid = self.enqueue()[0]
        emit = self.e._emit

        def cancel_on_claim(job_id):
            emit(job_id)
            if self.job(job_id)["status"] == "running" and job_id not in self.e.cancel_flags:
                self.e.cancel(job_id)

        self.e._execute = Mock(side_effect=AssertionError("execution started after cancellation"))
        with patch.object(self.e, "_emit", side_effect=cancel_on_claim):
            self.e._run(jid)
        self.e._execute.assert_not_called()
        self.assertEqual(self.job(jid)["status"], "cancelled")

    def test_cancel_during_media_lock_does_not_submit(self):
        jid = self.enqueue()[0]
        self.mark_running(jid)
        self.e.comfy.wait.return_value = [{"filename": "offline"}]

        @contextmanager
        def lock():
            self.e.cancel(jid)
            yield

        with patch.object(engine_module, "_media_lock", lock):
            with self.assertRaises(InterruptedError):
                self.e._run_graph(jid, {}, "save", self.root / "out.png", lambda: jid in self.e.cancel_flags)
        self.e.comfy.submit.assert_not_called()

    def test_pending_cancel_deletes_only_owned_prompt(self):
        jid = self.enqueue()[0]
        self.mark_running(jid)
        pending = {"own-prompt", "foreign-prompt"}
        self.e.comfy.submit.return_value = "own-prompt"
        self.e.comfy.delete_pending.side_effect = pending.discard

        def wait(*_, **kw):
            self.e.cancel(jid)
            self.assertTrue(kw["cancelled"]())
            raise InterruptedError("cancelled")

        self.e.comfy.wait.side_effect = wait
        with self.assertRaises(InterruptedError):
            self.e._run_graph(jid, {}, "save", self.root / "out.png", lambda: jid in self.e.cancel_flags)
        self.assertEqual(pending, {"foreign-prompt"})
        self.e.comfy.interrupt.assert_not_called()
        self.e.comfy.download.assert_not_called()
        self.assertIsNone(self.e.current_prompt)

    def test_cancel_during_download_discards_local_file(self):
        jid = self.enqueue()[0]
        self.mark_running(jid)
        path = self.root / "download.png"
        self.e.comfy.submit.return_value = "own-prompt"
        self.e.comfy.wait.return_value = [{"filename": "offline"}]

        def download(_, dest):
            dest.write_bytes(b"opaque placeholder")
            self.e.cancel(jid)

        self.e.comfy.download.side_effect = download
        with self.assertRaises(InterruptedError):
            self.e._run_graph(jid, {}, "save", path, lambda: jid in self.e.cancel_flags)
        self.assertFalse(path.exists())
        self.e.comfy.interrupt.assert_not_called()

    def test_grok_cancel_does_not_interrupt_comfy(self):
        jid = self.enqueue(engine="grok")[0]
        self.mark_running(jid, "grok")
        self.e.cancel(jid)
        self.e.comfy.interrupt.assert_not_called()
        self.assertIn(jid, self.e.cancel_flags)

    def test_grok_progress_cancel_discards_returned_output(self):
        jid = self.enqueue(engine="grok")[0]
        self.mark_running(jid, "grok")
        path = self.root / "grok.png"

        def fake_generate(**kw):
            self.e.cancel(jid)
            kw["on_progress"](0.5, "Grok Imagine")
            if kw["cancelled"]():
                raise InterruptedError("已取消")
            return {"path": path, "prompt_id": "own-grok", "graph": {}}

        with patch.object(engine_module.grok, "generate", side_effect=fake_generate):
            with self.assertRaises(InterruptedError):
                self.e._execute_grok(jid, {**self.spec, "engine": "grok"}, path, lambda: jid in self.e.cancel_flags)
        self.e.comfy.interrupt.assert_not_called()
        self.assertFalse(path.exists())

    def test_restart_keeps_queued_and_interrupts_running_then_retry(self):
        queued, running = self.enqueue(2)
        self.mark_running(running)
        self.e._recover()
        self.assertEqual(self.job(queued)["status"], "queued")
        self.assertEqual(self.job(running)["status"], "interrupted")
        retried = self.e.retry(running)[0]
        self.assertEqual(self.job(retried)["spec"], self.job(running)["spec"])
        self.assertEqual(self.job(retried)["status"], "queued")
        self.assertEqual(self.e._next(), queued)

    def test_failure_retry_preserves_seed_and_succeeds(self):
        jid = self.enqueue()[0]
        self.e._execute = Mock(side_effect=RuntimeError("offline failure"))
        self.e._run(jid)
        self.assertEqual(self.job(jid)["status"], "failed")
        retry = self.e.retry(jid)[0]
        self.assertEqual(self.job(retry)["spec"]["seed"], 37)
        self.e._execute = lambda job_id, _: self.output(job_id)
        self.e._run(retry)
        result = self.job(retry)
        self.assertEqual(result["status"], "done")
        self.assertTrue(Path(result["result"]["path"]).exists())
        self.assertEqual(len(self.e.store.q("select * from images")), 1)
        self.assertEqual(self.job(jid)["status"], "failed")
        emitted = []
        while not self.events.empty():
            emitted.append(self.events.get_nowait())
        self.assertTrue(any(kind == "job" and data["id"] == retry and data["status"] == "done" for kind, data in emitted))
        self.assertTrue(any(kind == "image" and data["job_id"] == retry for kind, data in emitted))

    def test_batch_order_and_manual_move(self):
        ids = self.enqueue(4)
        ordered = lambda: [r["id"] for r in self.e.store.q("select id from jobs where status='queued' order by ord")]
        self.assertEqual(ordered(), ids)
        self.e.move(ids[-1], "top")
        self.assertEqual(ordered(), [ids[-1], *ids[:-1]])
        self.e.cancel(ids[-1])
        self.assertEqual(self.e._next(), ids[0])

    def test_crash_after_finish_preserves_done_and_gallery_together(self):
        jid = self.enqueue()[0]
        self.e._execute = lambda *_: self.output(jid)
        finish = self.e._finish

        def crash(*args):
            finish(*args)
            raise ProcessExit()

        with patch.object(self.e, "_finish", side_effect=crash):
            with self.assertRaises(ProcessExit):
                self.e._run(jid)
        self.e.store.db.close()
        self.e.store = Store(self.root / "queue.sqlite3")
        self.addCleanup(self.e.store.db.close)
        self.e._recover()
        self.assertEqual(self.job(jid)["status"], "done")
        self.assertEqual(self.e.store.q("select job_id from images")[0]["job_id"], jid)
        meta = json.loads((self.root / (jid + ".json")).read_text())
        self.assertEqual(meta["job"], jid)

    def test_failed_completion_transaction_rolls_back_image_index(self):
        jid = self.enqueue()[0]
        with self.e.store.tx() as db:
            db.execute("create trigger reject_done before update of status on jobs when new.status='done' begin select raise(ABORT, 'offline injected failure'); end")
        self.e._execute = lambda *_: self.output(jid)
        self.e._run(jid)
        self.assertEqual(self.job(jid)["status"], "failed")
        self.assertIn("offline injected failure", self.job(jid)["error"])
        self.assertEqual(self.e.store.q("select * from images"), [])

    def test_cancel_before_final_commit_cannot_become_done(self):
        jid = self.enqueue()[0]

        def execute(*_):
            out = self.output(jid)
            self.e.cancel(jid)
            return out

        self.e._execute = execute
        self.e._run(jid)
        self.assertEqual(self.job(jid)["status"], "cancelled")
        self.assertEqual(self.e.store.q("select * from images"), [])

    def test_late_cancel_after_done_is_noop(self):
        jid = self.enqueue()[0]
        self.e._execute = lambda *_: self.output(jid)
        self.e._run(jid)
        self.e.cancel(jid)
        self.assertEqual(self.job(jid)["status"], "done")
        self.assertNotIn(jid, self.e.cancel_flags)
        self.e.comfy.interrupt.assert_not_called()

    def test_comfy_cancelled_wait_never_polls_or_requests(self):
        client = comfy_module.Comfy("http://offline.invalid")
        client._req = Mock(side_effect=AssertionError("request forbidden"))
        with self.assertRaises(InterruptedError):
            client.wait("own-prompt", "save", cancelled=lambda: True)
        client._req.assert_not_called()

    def test_comfy_delete_is_prompt_scoped(self):
        client = comfy_module.Comfy("http://offline.invalid")
        client._req = Mock(return_value={})
        client.delete_pending("own-prompt")
        client._req.assert_called_once_with("POST", "/queue", {"delete": ["own-prompt"]}, timeout=5)

    def test_grok_dispatches_and_completes_when_comfy_offline(self):
        self.e.comfy.online.return_value = False
        jid = self.enqueue(engine="grok")[0]
        seen_engine = []

        def fake_exec(job_id, spec):
            seen_engine.append(self.e.current_engine)
            return self.output(job_id)

        self.e._execute = fake_exec
        dispatched = self.e._dispatch_next(wait_offline=False)
        self.assertEqual(dispatched, jid)
        self.assertEqual(seen_engine, ["grok"])
        self.assertEqual(self.job(jid)["status"], "done")
        self.assertEqual(len(self.e.store.q("select * from images")), 1)
        self.e.comfy.online.assert_not_called()

    def test_qwen_waits_when_comfy_offline(self):
        self.e.comfy.online.return_value = False
        jid = self.enqueue(engine="qwen")[0]
        dispatched = self.e._dispatch_next(wait_offline=False)
        self.assertIsNone(dispatched)
        self.assertEqual(self.job(jid)["status"], "queued")
        emitted = []
        while not self.events.empty():
            emitted.append(self.events.get_nowait())
        self.assertTrue(any(kind == "engine" and data == {"online": False} for kind, data in emitted))


if __name__ == "__main__":
    unittest.main()
