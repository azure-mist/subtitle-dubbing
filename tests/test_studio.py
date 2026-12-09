import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app
import engine
import grouping
import jobs
import workspace as ws


def sample(path, seconds=0.4):
    sf.write(
        path,
        np.random.default_rng(20).normal(0, 0.1, round(engine.RATE * seconds)),
        engine.RATE,
    )


class GroupTests(unittest.TestCase):
    def test_reject_invalid_ends(self):
        for ends in ([0, 3], [1, 1, 3], [1, 2], [True, 3], [4], [], [11]):
            with self.assertRaises(ValueError):
                grouping.partitions(ends, 11 if ends == [11] else 3)

    def test_context_and_voice_boundary(self):
        rows = [
            dict(number=i, start=100 * i, end=100 * i + 99, en=str(i))
            for i in range(90)
        ]
        model = Mock()
        model.plan.side_effect = lambda lines, *args: grouping.partitions(
            grouping.rules(lines), len(lines)
        )
        groups = sum(
            grouping.generate(
                rows, "en", True, model, lambda: None, print, {}, {45: "B"}
            ),
            [],
        )
        self.assertEqual([n for g in groups for n in g["ids"]], list(range(90)))
        self.assertTrue(all(len(g["ids"]) <= 10 for g in groups))
        self.assertIn([45], [g["ids"] for g in groups])
        self.assertEqual(model.plan.call_args_list[1].args[0][0], "30")

    def test_bad_model_falls_back(self):
        session = grouping.Session()
        session.used = True
        seen = []
        with patch("grouping.ask", return_value=[1]) as ask:
            self.assertEqual(
                session.plan(["Hello", "world."], lambda: None, seen.append), [(0, 2)]
            )
            self.assertEqual(ask.call_count, 2)
            self.assertTrue(seen)

    def test_task_names(self):
        self.assertEqual(
            ws.task_name("L0903_01-02.zh-en.srt", "COMP5423"), "COMP5423_L0903_01-02"
        )
        for bad in ("..", "con", "x/y", "a:b", "abc."):
            with self.assertRaises(HTTPException):
                ws.folder(bad, exists=False)

    def test_severity(self):
        self.assertEqual(
            [engine.severity(x) for x in [200, -201, 500, 501, 1000, 1001]],
            [0, 1, 1, 2, 2, 3],
        )

    def test_early_start_is_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            sample(d / "long.wav", 1.4)
            sample(d / "short.wav")
            items = [
                (SimpleNamespace(start=1000, end=2000, number=1), d / "long.wav"),
                (SimpleNamespace(start=2000, end=3000, number=2), d / "short.wav"),
            ]
            report = []
            engine.assemble(
                items, d / "out.wav", 3000, 1.5, "natural", lambda: False, report=report
            )
            self.assertEqual([r["start"] for r in report], [600, 2000])
            self.assertEqual(report[0]["speed"], 1)

    def test_retry_retains_better_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "retries").mkdir()
            sample(d / "long.wav", 3)
            alt = d / "retries" / "short.wav"
            sample(alt)
            report = []
            retry = Mock(return_value=alt)
            engine.assemble(
                [(SimpleNamespace(start=0, end=1000, number=1), d / "long.wav")],
                d / "out.wav",
                1000,
                1.5,
                "natural",
                lambda: False,
                report=report,
                retry=retry,
            )
            retry.assert_called_once()
            self.assertEqual(report[0]["choice"], "retries")


class StudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.enterContext(
            patch.multiple(
                ws,
                DATA=root,
                RUNS=root / "runs",
                OUT=root / "outputs",
                CUSTOM=root / "voices",
            )
        )
        self.enterContext(patch.object(app, "CUSTOM", ws.CUSTOM))
        ws.CUSTOM.mkdir()
        sample(ws.CUSTOM / "demo.wav")
        ws.save(ws.CUSTOM / "defaults.json", dict(zh="demo.wav", en="demo.wav"))
        self.calls = []

        def render(text, lang, voice, path):
            self.calls.append(text)
            sample(path)

        self.enterContext(patch("engine.Synthesizer", return_value=Mock(render=render)))
        self.client = self.enterContext(
            TestClient(
                app.app, base_url="http://127.0.0.1", headers={"X-Workbench": "1"}
            )
        )
        self.path = "/api/task/C_L01/en"
        self.data = grouping.srt(
            [
                dict(start=i * 3000, end=i * 3000 + 2500, text=f"测试{i}。\nHello {i}.")
                for i in range(4)
            ]
        ).encode()
        self.upload()
        self.d = ws.folder("C_L01", "en")

    def wait(self):
        for _ in range(400):
            with jobs.lock:
                if not jobs.active:
                    return
            time.sleep(0.01)
        self.fail("队列未结束")

    def tearDown(self):
        self.wait()

    def upload(self, data=None, conflict="ask"):
        resp = self.client.post(
            "/api/import?course=C&lang=en&smart=false&conflict=" + conflict,
            files={"file": ("L01.zh-en.srt", data or self.data)},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.wait()
        return resp.json()

    def detail(self):
        data = self.client.get(self.path).json()
        self.assertNotEqual(data["status"], "error", data.get("error"))
        return data

    def do(self, action, **kw):
        resp = self.client.post(self.path, json=dict(action=action, **kw))
        self.assertEqual(resp.status_code, 200, resp.text)
        self.wait()
        return self.detail()

    def test_reuse_and_corruption(self):
        self.do("preview", flag=True)
        self.do("preview")
        self.assertEqual(len(list((self.d / "previews").glob("*.wav"))), 3)
        result = self.do("render")
        self.assertEqual(len(self.calls), 5)
        self.assertTrue((self.d / "aligned.srt").is_file())
        p = ws.audio(self.d, "clips", result["groups"][3]["key"])
        p.write_bytes(b"RIFF")
        self.do("render", flag=True)
        self.assertTrue(engine.valid(p))
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(len(list(ws.output("C_L01").glob("*.wav"))), 2)
        self.do("edit", value="Changed.")
        self.do("render")
        self.assertEqual(self.calls[6:], ["Changed."])

    def test_merge_split_and_languages(self):
        result = self.do("merge")
        self.assertEqual(result["groups"][0]["ids"], [1, 2])
        self.assertEqual(result["total"], 3)
        self.assertEqual(len(self.do("split", value="1")["groups"]), 4)
        self.client.post("/api/language/C_L01/zh?smart=false").raise_for_status()
        self.wait()
        self.assertEqual(len(ws.load(self.d.parent / "zh" / "groups.json")), 4)
        self.assertTrue(self.upload()["existing"])
        self.assertTrue(self.upload(self.data + b"\n")["conflict"])
        self.assertEqual(self.upload(self.data + b"\n", "new")["name"], "C_L01_02")

    def test_resume_interrupted_clip(self):
        data = self.do("render")
        g = data["groups"][2]
        jobs.update("C_L01", "en", status="running", pending=[2, "clips", g["key"]])
        jobs.recover()
        self.assertEqual(self.detail()["status"], "interrupted")
        self.do("resume")
        self.assertEqual(self.calls[4:], [g["text"]])

    def test_recovery_reason_and_stale_request(self):
        self.do("render")
        jobs.update("C_L01", "en", status="running", phase="合成片段")
        jobs.recover()
        t = self.detail()
        self.assertIn("合成片段", t["phase"])
        item = dict(name="C_L01", lang="en", revision=t["revision"], interruption="old")
        self.assertEqual(self.client.post("/api/recover", json=[item]).status_code, 409)
        item["interruption"] = t["interruption"]
        self.assertEqual(self.client.post("/api/recover", json=[item]).status_code, 200)
        self.wait()
        self.assertEqual(self.detail()["status"], "done")
        self.assertEqual(self.client.post("/api/recover", json=[item]).status_code, 409)

    def test_recover_respects_manual_stop(self):
        for phase, expected in (("正在暂停", "paused"), ("正在停止", "cancelled")):
            jobs.update("C_L01", "en", status="running", phase=phase)
            jobs.recover()
            self.assertEqual(self.detail()["status"], expected)

    def test_cleanup_and_foreign_origin(self):
        self.do("preview")
        self.do("render")
        self.assertGreater(ws.cleanup("C_L01", "previews", False), 0)
        self.assertGreater(ws.cleanup("C_L01", "previews", True), 0)
        self.assertTrue(list((self.d / "clips").glob("*.wav")))
        self.assertEqual(
            self.client.post(
                self.path,
                headers={"origin": "https://example.com"},
                json={"action": "merge"},
            ).status_code,
            403,
        )
        ws.cleanup("C_L01", "task", True)
        self.assertFalse(self.d.exists())
        self.assertTrue(ws.output("C_L01").exists())

    def test_settings_and_voice_rename(self):
        t = self.do("render")
        s = t["settings"]
        s["threshold"] = 600
        self.assertFalse(self.do("settings", settings=s)["dirty"])
        self.client.post("/api/voice?name=demo.wav&label=new").raise_for_status()
        self.assertEqual(self.detail()["settings"]["voice"], "new.wav")
        self.do("render")
        self.assertEqual(len(self.calls), 4)

    def test_incremental_update_and_zip(self):
        self.do("render")
        self.upload(self.data.replace(b"Hello 1.", b"Updated."), "update")
        self.do("render")
        self.assertEqual(self.calls[4:], ["Updated."])
        result = self.client.get("/api/batch.zip", params={"items": '[["C_L01","en"]]'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.content[:2], b"PK")

    def test_pause_then_continue(self):
        original = engine.Synthesizer.return_value.render

        def interrupt(*args):
            original(*args)
            if len(self.calls) == 1:
                jobs.control("C_L01", "en", "pause")

        engine.Synthesizer.return_value.render = interrupt
        t = self.do("render")
        self.assertEqual(t["status"], "paused")
        self.assertEqual(t["done"], 1)
        self.assertEqual(self.do("resume")["status"], "done")
        self.assertEqual(len(self.calls), 4)

    def test_stale_edit(self):
        before = self.detail()
        self.do("merge")
        response = self.client.post(
            self.path,
            json={
                "action": "edit",
                "value": "overwrite",
                "revision": before["revision"],
            },
        )
        self.assertEqual(response.status_code, 409)

    def test_rebuild_with_no_model(self):
        with patch.object(grouping.Session, "plan", return_value=[(0, 2), (2, 4)]):
            result = self.do("group", flag=True)
        self.assertEqual([g["ids"] for g in result["groups"]], [[1, 2], [3, 4]])
        self.assertEqual(result["groups"][0]["text"], "Hello 0. Hello 1.")

    def launch(self, button, source, names=("C_L01",)):
        items = [
            dict(name=n, lang="en", revision=jobs.state(n, "en")["revision"])
            for n in names
        ]
        return self.client.post(
            "/api/start", json=dict(button=button, source=source, items=items)
        )

    def test_manual_grouping_only(self):
        self.assertFalse(self.detail()["has_groups"])
        with patch.object(grouping.Session, "plan") as plan:
            self.client.post("/api/language/C_L01/zh?smart=true").raise_for_status()
            self.wait()
            plan.assert_not_called()
        for button in ("trial", "generate", "batch"):
            self.assertEqual(self.launch(button, "groups").status_code, 409)
        self.launch("trial", "original").raise_for_status()
        self.wait()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(
            self.client.get(
                "/api/file/C_L01/en/previews?source=original&index=2"
            ).status_code,
            200,
        )

    def test_independent_sources(self):
        self.do("merge")
        self.do("edit", value="Edited group")
        groups = (self.d / "groups.json").read_bytes()
        self.launch("generate", "original").raise_for_status()
        self.wait()
        self.assertEqual(self.calls, [f"Hello {i}." for i in range(4)])
        self.assertEqual(groups, (self.d / "groups.json").read_bytes())
        self.assertTrue((self.d / "original-aligned.srt").exists())
        self.launch("generate", "groups").raise_for_status()
        self.wait()
        self.assertEqual(self.calls[4], "Edited group")
        self.assertEqual(len(list(ws.output("C_L01").glob("*.wav"))), 2)

    def test_batch_controls(self):
        from threading import Event

        self.upload(self.data + b"\n", "new")
        names = ("C_L01", "C_L01_02")
        self.do("merge")
        self.assertEqual(self.launch("batch", "groups", names).status_code, 409)
        gate = Event()
        started = Event()
        original = engine.Synthesizer.return_value.render

        def slow(*args):
            started.set()
            gate.wait(3)
            original(*args)

        engine.Synthesizer.return_value.render = slow
        run = self.launch("batch", "original", names).json()["id"]
        self.assertTrue(started.wait(2))

        def control(op):
            self.client.post(f"/api/control/{run}/{op}").raise_for_status()

        control("pause")
        gate.set()
        self.wait()
        self.assertEqual([jobs.state(n, "en")["status"] for n in names], ["paused"] * 2)
        gate.clear()
        started.clear()
        control("resume")
        self.assertTrue(started.wait(2))
        control("cancel")
        gate.set()
        self.wait()
        self.assertEqual(
            [jobs.state(n, "en")["status"] for n in names], ["cancelled"] * 2
        )
        self.assertEqual(len(self.calls), 2)

    def test_group_stop_preserves_edit(self):
        self.do("edit", value="Keep this edit")

        def cancel(lines, check, notice):
            jobs.control("C_L01", "en", "cancel")
            return [(0, len(lines))]

        with patch.object(grouping.Session, "plan", side_effect=cancel):
            result = self.do("group", flag=True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["groups"][0]["text"], "Keep this edit")

    def test_fallback_reason(self):
        def fallback(lines, check, notice):
            notice("模型遗漏字幕")
            return [(0, len(lines))]

        with patch.object(grouping.Session, "plan", side_effect=fallback):
            result = self.do("group", flag=True)
        self.assertEqual(
            result["fallbacks"], [dict(start=1, end=4, reason="模型遗漏字幕")]
        )
        self.assertIn("第 1–4 条", result["notice"])

    def test_batch_settings_and_language(self):
        self.upload(self.data + b"\n", "new")
        names = ["C_L01", "C_L01_02"]
        items = [dict(name=n, lang="en", revision=1) for n in names]
        settings = dict(
            voice="demo.wav",
            mode="strict",
            limit=1.75,
            gap=230,
            early=120,
            threshold=640,
        )
        payload = dict(items=items, lang="zh", settings=settings)
        items[1]["revision"] = 99
        self.assertEqual(
            self.client.post("/api/settings", json=payload).status_code, 409
        )
        self.assertFalse((ws.folder(names[0], "zh") / "rows.json").exists())
        items[1]["revision"] = 1
        response = self.client.post("/api/settings", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        for n in names:
            self.assertEqual(jobs.state(n, "zh")["settings"], settings)
            self.assertEqual(jobs.state(n, "en")["settings"]["mode"], "natural")
            self.assertFalse(jobs.state(n, "zh")["has_groups"])

    def test_language_missing_keeps_whole_list(self):
        self.upload(
            grouping.srt([dict(start=0, end=800, text="Hello.")]).encode(), "new"
        )
        items = [dict(name=n, lang="en", revision=1) for n in ("C_L01", "C_L01_02")]
        response = self.client.post(
            "/api/settings",
            json=dict(items=items, lang="zh", settings=dict(voice="demo.wav")),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("C_L01_02", response.text)
        self.assertFalse((ws.folder("C_L01", "zh") / "rows.json").exists())

    def test_group_scope_validation_and_order(self):
        self.upload(self.data + b"\n", "new")
        names = ["C_L01_02", "C_L01"]
        items = [
            dict(name=n, lang="en", revision=jobs.state(n, "en")["revision"])
            for n in names
        ]

        def submit(scope, targets):
            return self.client.post("/api/group", json=dict(scope=scope, items=targets))

        self.assertEqual(submit("current", items).status_code, 400)
        self.assertEqual(
            submit("all", [items[0], dict(items[1], revision=99)]).status_code, 409
        )
        self.assertEqual(jobs.state(names[0], "en")["operation"], "import")
        order = []

        def split(lines, check, notice):
            order.append(jobs.active[0])
            return [(0, len(lines))]

        with patch.object(grouping.Session, "plan", side_effect=split):
            submit("current", items[:1]).raise_for_status()
            self.wait()
            self.assertFalse(self.detail()["has_groups"])
            items[0]["revision"] += 1
            submit("all", items).raise_for_status()
            self.wait()
        self.assertEqual(order, [names[0], *names])
        self.assertTrue(self.detail()["has_groups"])

    def test_cancel_group_batch(self):
        from threading import Event

        self.upload(self.data + b"\n", "new")
        names = ["C_L01", "C_L01_02"]
        items = [
            dict(name=n, lang="en", revision=jobs.state(n, "en")["revision"])
            for n in names
        ]
        gate = Event()
        started = Event()

        def slow(lines, check, notice):
            started.set()
            gate.wait(3)
            return [(0, len(lines))]

        with patch.object(grouping.Session, "plan", side_effect=slow) as plan:
            response = self.client.post(
                "/api/group", json=dict(scope="all", items=items)
            )
            self.assertTrue(started.wait(2))
            self.client.post(
                "/api/control/" + response.json()["id"] + "/cancel"
            ).raise_for_status()
            gate.set()
            self.wait()
            plan.assert_called_once()
        for name in names:
            self.assertEqual(jobs.state(name, "en")["status"], "cancelled")
            self.assertFalse(jobs.state(name, "en")["has_groups"])
