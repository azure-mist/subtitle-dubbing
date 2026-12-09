import json
import errno
import tempfile
import zipfile
from starlette.background import BackgroundTask
import http.client
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
from typing import Literal
import uuid

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from captions import parse
from engine import backend_config
import engine
import jobs
import grouping
import workspace as ws
from workspace import CUSTOM, voices

WEB = Path(__file__).parent / "web"
app = FastAPI(docs_url=None, redoc_url=None, version="1.0.1")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.middleware("http")
async def local_only(request, call_next):
    origin = request.headers.get("origin")
    if request.method == "POST" and request.headers.get("x-workbench") != "1":
        return PlainTextResponse("缺少本地工作台标识", status_code=403)
    if origin and origin != str(request.base_url).rstrip("/"):
        return PlainTextResponse("仅允许本地同源请求", status_code=403)
    return await call_next(request)


@app.get("/api/version")
def version():
    return {"version": app.version}


@app.get("/api/info")
def info():
    try:
        online = bool(backend_config())
    except Exception:
        online = False
    return dict(
        online=online,
        voices=list(voices()),
        defaults=ws.defaults(),
        model=grouping.MODEL,
        version="1.0.1",
    )


@app.get("/api/voices/{name}")
def reference(name: str):
    if name not in voices():
        raise HTTPException(404)
    return FileResponse(voices()[name])


@app.post("/api/voices")
def upload_voice(file: UploadFile):
    import subprocess

    CUSTOM.mkdir(parents=True, exist_ok=True)
    name = safe_stem(file.filename) + "-" + uuid.uuid4().hex[:8] + ".wav"
    target = CUSTOM / name
    data = file.file.read(32 * 1024**2 + 1)
    if len(data) > 32 * 1024**2:
        raise HTTPException(400, "参考音频最大 32 MB")
    try:
        audio = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-protocol_whitelist",
                "pipe",
                "-i",
                "pipe:0",
                "-t",
                "30",
                "-ac",
                "1",
                "-ar",
                "24000",
                "-f",
                "s16le",
                "pipe:1",
            ],
            input=data,
            capture_output=True,
            timeout=40,
            check=True,
        ).stdout
    except subprocess.SubprocessError:
        raise HTTPException(400, "音频解码失败，请换用 WAV 或 MP3")
    if len(audio) < 48000:
        raise HTTPException(400, "参考音频至少需要 1 秒")
    import wave

    with wave.open(str(target), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(audio)
    return dict(name=name)


def safe_stem(name):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).stem).strip(". ")
    return stem[:65] or "字幕"


class Settings(BaseModel):
    voice: str
    mode: Literal["natural", "strict", "free"] = "natural"
    limit: float = Field(default=1.5, ge=1, le=2)
    early: int = Field(default=500, ge=0, le=500)
    gap: int = Field(default=150, ge=0, le=1000)
    threshold: int = Field(default=500, gt=200, lt=1000)


class Command(BaseModel):
    action: str
    settings: Settings | None = None
    index: int = Field(default=0, ge=0)
    value: str = ""
    flag: bool = False
    revision: int | None = None


def begin(name, lang):
    root = ws.folder(name)
    directory = ws.folder(name, lang)
    meta = ws.load(root / "run.json")
    cues = parse((root / meta["source"]).read_bytes())
    rows = [dict(number=i, **c) for i, c in enumerate(cues, 1) if c[lang]]
    if not rows:
        raise HTTPException(400, "该文件没有所选语言的字幕")
    t = meta["tracks"].setdefault(
        lang, dict(settings=Settings(voice=ws.defaults()[lang]).model_dump())
    )
    old = ws.load(directory / "groups.json")
    previous = dict(rows=ws.load(directory / "rows.json"), groups=old) if old else None
    keep, voices_by_row = grouping.reuse(previous, rows, lang, False, False)
    groups = [
        keep.get(i)
        or dict(
            grouping.make_group([r], lang, voices_by_row.get(r["number"], "")),
            uid=uuid.uuid4().hex,
        )
        for i, r in enumerate(rows)
    ]
    ws.save_groups(directory, groups)
    t.update(
        smart=False,
        has_groups=False,
        dirty=True,
        fallbacks=[],
        end=max(c["end"] for c in cues),
        total=len(rows),
        done=len(rows),
        grouped=True,
        status="ready",
        operation="import",
        options={},
        notice="",
        pending=None,
        revision=t.get("revision", 0) + 1,
    )
    ws.save(directory / "rows.json", rows)
    ws.save(root / "run.json", meta)


@app.post("/api/import")
def upload(
    file: UploadFile,
    lang: Literal["zh", "en"],
    course: str = "",
    conflict: Literal["ask", "update", "new"] = "ask",
):
    suffix = Path(file.filename).suffix.lower()
    if suffix not in (".srt", ".vtt"):
        raise HTTPException(400, "仅支持 SRT、VTT")
    raw = file.file.read(8 * 1024**2 + 1)
    if len(raw) > 8 * 1024**2:
        raise HTTPException(400, "字幕文件超过 8 MB")
    try:
        cues = parse(raw)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not any(c[lang] for c in cues):
        raise HTTPException(400, "没有所选语言的字幕")
    with jobs.lock:
        base = ws.task_name(file.filename, course)
        name = base
        root = ws.folder(name, exists=False)
        meta = ws.load(root / "run.json")
        if meta and (root / meta["source"]).read_bytes() == raw:
            if lang not in meta["tracks"]:
                begin(name, lang)
            return dict(name=name, existing=True)
        if meta and conflict == "ask":
            return dict(conflict=True, name=name)
        if conflict == "new" or not meta:
            n = 2
            while root.exists() or ws.output(name).exists():
                name = f"{base}_{n:02}"
                root = ws.folder(name, exists=False)
                n += 1
            meta = dict(tracks={})
        jobs.idle(name)
        oldsource = meta.get("source")
        meta.update(source="source" + suffix, filename=file.filename, version="1.0.1")
        ws.save(root / meta["source"], raw)
        ws.save(root / "run.json", meta)
        if oldsource in ("source.srt", "source.vtt") and oldsource != meta["source"]:
            (root / oldsource).unlink(missing_ok=True)
        for other, info in list(meta["tracks"].items()):
            if other != lang:
                if any(c[other] for c in cues):
                    begin(name, other)
                else:
                    jobs.update(
                        name,
                        other,
                        status="error",
                        grouped=False,
                        error="新文件不含该语言",
                        operation="missing",
                    )
        begin(name, lang)
        return dict(name=name)


@app.post("/api/language/{name}/{lang}")
def language(name: str, lang: Literal["zh", "en"]):
    with jobs.lock:
        if lang not in ws.load(ws.folder(name) / "run.json")["tracks"]:
            begin(name, lang)
    return {}


def has_groups(t):
    return t.get("has_groups", t.get("smart", False) and t["grouped"])


class WorkItem(BaseModel):
    name: str
    lang: Literal["zh", "en"]
    revision: int


class BatchSettings(BaseModel):
    items: list[WorkItem] = Field(min_length=1)
    lang: Literal["zh", "en"]
    settings: Settings


@app.post("/api/settings")
def batch_settings(request: BatchSettings):
    lang = request.lang
    with jobs.lock:
        if request.settings.voice not in voices():
            raise HTTPException(400, "音色无效")
        # Validate the entire list before creating tracks or invalidating previews.
        for item in request.items:
            name = item.name
            root = ws.folder(name)
            meta = ws.load(root / "run.json")
            tracks = meta["tracks"]
            current = tracks.get(item.lang)
            if not current or current["revision"] != item.revision:
                raise HTTPException(409, f"{name} 已更新，请刷新后重试")
            jobs.idle(name)
            for target in (current, tracks.get(lang)):
                if target and (target["status"] == "paused" or not target["grouped"]):
                    raise HTTPException(409, f"{name} 请先结束当前任务")
            if lang not in tracks:
                cues = parse((root / meta["source"]).read_bytes())
                if not any(c[lang] for c in cues):
                    raise HTTPException(400, f"{name} 没有所选语言的字幕，未切换")
        for name in dict.fromkeys(x.name for x in request.items):
            if lang not in ws.load(ws.folder(name) / "run.json")["tracks"]:
                begin(name, lang)
            apply_settings(name, lang, request.settings)
    return {}


def apply_settings(name, lang, settings):
    if jobs.state(name, lang)["settings"] != settings.model_dump():
        action(name, lang, Command(action="settings", settings=settings))


class RecoveryItem(WorkItem):
    interruption: str | None = None


@app.post("/api/recover")
def resume_interrupted(items: list[RecoveryItem]):
    with jobs.lock:
        if not items or len({(i.name.casefold(), i.lang) for i in items}) != len(items):
            raise HTTPException(400, "恢复列表无效")
        for item in items:
            _, t = track(item.name, item.lang)
            if (
                t["status"] not in ("interrupted", "error")
                or t["operation"] not in ("group", "render", "preview", "regenerate")
                or t["revision"] != item.revision
                or t.get("interruption") != item.interruption
            ):
                raise HTTPException(409, f"{item.name} 状态已变化，请到任务管理查看")
        for item in items:
            jobs.control(item.name, item.lang, "resume")
    return {}


class GroupRequest(BaseModel):
    items: list[WorkItem] = Field(min_length=1)
    scope: Literal["current", "all"]


def enqueue_group(name, lang, d, t, **options):
    (d / "grouping.json").unlink(missing_ok=True)
    rows = ws.load(d / "rows.json")
    ws.save(d / "previous.json", dict(rows=rows, groups=ws.load(d / "groups.json", [])))
    jobs.update(
        name,
        lang,
        smart=True,
        has_groups=has_groups(t),
        revision=t["revision"] + 1,
        done=0,
        total=len(rows),
        notice="",
        fallbacks=[],
        pending=None,
    )
    jobs.enqueue(name, lang, "group", reset=True, **options)


@app.post("/api/group")
def group_files(request: GroupRequest):
    with jobs.lock:
        keys = {(x.name.casefold(), x.lang) for x in request.items}
        if len(keys) != len(request.items) or (
            request.scope == "current" and len(keys) != 1
        ):
            raise HTTPException(400, "文件选择无效")
        checked = []
        for item in request.items:
            d, t = track(item.name, item.lang)
            jobs.idle(item.name, item.lang)
            if (
                not t["grouped"]
                or t["status"] == "paused"
                or t["revision"] != item.revision
            ):
                raise HTTPException(409, f"{item.name} 已变化或未就绪，请刷新后再分组")
            checked.append((item.name, item.lang, d, t))
        run_id = uuid.uuid4().hex
        for order, args in enumerate(checked):
            enqueue_group(
                *args,
                run_id=run_id,
                scope=request.scope,
                order=order,
                size=len(checked),
            )
        return dict(id=run_id)


class Start(BaseModel):
    settings: Settings | None = None
    items: list[WorkItem] = Field(min_length=1)
    source: Literal["original", "groups"]
    button: Literal["trial", "generate", "batch"]
    version: bool = False


@app.post("/api/start")
def start(request: Start):
    with jobs.lock:
        keys = [(x.name, x.lang) for x in request.items]
        if len(set(keys)) != len(keys) or (
            request.button != "batch" and len(keys) != 1
        ):
            raise HTTPException(400, "文件选择无效")
        for x in request.items:
            d, t = track(x.name, x.lang)
            jobs.idle(x.name, x.lang)
            if (
                not t["grouped"]
                or x.revision != t["revision"]
                or t["status"] == "paused"
            ):
                raise HTTPException(409, "请先刷新或结束暂停中的任务")
            if request.source == "groups" and not has_groups(t):
                raise HTTPException(409, f"{x.name} 尚未分组")
            if (
                request.settings.voice if request.settings else t["settings"]["voice"]
            ) not in voices():
                raise HTTPException(400, f"{x.name} 缺少参考音色")
        run_id = uuid.uuid4().hex
        for order, k in enumerate(keys):
            if request.settings:
                apply_settings(*k, request.settings)
            d, t = track(*k)
            count = len(
                ws.load(
                    d / ("rows.json" if request.source == "original" else "groups.json")
                )
            )
            trial = request.button == "trial"
            n = min(count, 3) if trial else count
            jobs.update(*k, revision=t["revision"] + 1, done=0, total=n, pending=None)
            jobs.enqueue(
                *k,
                "preview" if trial else "render",
                indices=list(range(n)) if trial else [],
                button=request.button,
                run_id=run_id,
                order=order,
                source=request.source,
                version=request.version,
            )
        return dict(id=run_id)


@app.post("/api/control/{run_id}/{op}")
def control_set(run_id: str, op: Literal["pause", "resume", "cancel"]):
    with jobs.lock:
        items = [
            (t["options"]["order"], name, lang, t["status"])
            for name, data in ws.tasks()
            for lang, t in data["tracks"].items()
            if t.get("options", {}).get("run_id") == run_id
        ]
        for _, name, lang, status in sorted(items):
            if (op == "resume" and status == "paused") or (
                op != "resume"
                and (
                    status in ("running", "queued")
                    or (op == "cancel" and status == "paused")
                )
            ):
                jobs.control(name, lang, op)
        return {}


@app.get("/api/tasks")
def listing():
    with jobs.lock:
        return dict(
            tasks=[
                dict(name=name, lang=lang, **t)
                for name, data in ws.tasks()
                for lang, t in data["tracks"].items()
            ],
            queue=jobs.waiting.copy(),
            active=jobs.active,
        )


def track(name, lang):
    d = ws.folder(name, lang)
    if lang not in ws.load(d.parent / "run.json")["tracks"]:
        raise HTTPException(404, "该语言尚未导入")
    return d, jobs.state(name, lang)


@app.get("/api/task/{name}/{lang}")
def detail(name: str, lang: str):
    with jobs.lock:
        d, t = track(name, lang)
        groups = ws.load(d / "groups.json", []) if t["grouped"] else []
        report = (
            ws.load(d / "alignment.json", [])
            if not t.get("dirty", True) and t.get("output_source") != "original"
            else []
        )
        files = {k: {p.stem for p in (d / k).glob("*.wav")} for k in ws.KINDS}
        for i, g in enumerate(groups):
            g["files"] = [k for k in files if g.get("key") in files[k]]
            if i < len(report):
                g["timing"] = report[i]
        return dict(rows=ws.load(d / "rows.json"), groups=groups, **t)


def invalidate(d, g):
    if g.get("key"):
        ws.audio(d, "previews", g["key"]).unlink(missing_ok=True)
    for k in ("key", "choice", "manual", "preview"):
        g.pop(k, None)


def edit(d, groups, c):
    i = c.index
    g = groups[i]
    rows = {r["number"]: r for r in ws.load(d / "rows.json")}
    if c.action == "edit":
        if not c.value.strip() or len(c.value) > 10000:
            raise HTTPException(400, "文本为空或过长")
        if c.value.strip() != g["text"]:
            invalidate(d, g)
            g["text"] = c.value.strip()
    elif c.action == "voice":
        if c.value and c.value not in voices():
            raise HTTPException(400, "音色无效")
        invalidate(d, g)
        g["voice"] = c.value
    elif c.action == "merge":
        if i + 1 >= len(groups):
            raise HTTPException(400, "已是最后一组")
        other = groups[i + 1]
        if len(g["ids"]) + len(other["ids"]) > 10 or g["voice"] != other["voice"]:
            raise HTTPException(400, "合并不能超过 10 条或跨越不同音色")
        invalidate(d, g)
        invalidate(d, other)
        g.update(
            ids=g["ids"] + other["ids"],
            end=max(g["end"], other["end"]),
            text=grouping.join_text([g["text"], other["text"]], d.name),
        )
        groups.pop(i + 1)
    elif c.action == "split":
        ids = g["ids"]
        if not c.value.isdecimal() or int(c.value) not in ids[:-1]:
            raise HTTPException(400, "请选择组内的原字幕边界")
        cut = ids.index(int(c.value)) + 1
        invalidate(d, g)
        groups[i : i + 1] = [
            dict(
                grouping.make_group([rows[j] for j in part], d.name, g["voice"]),
                uid=uuid.uuid4().hex,
            )
            for part in (ids[:cut], ids[cut:])
        ]
    elif c.action == "select":
        if c.value not in ws.KINDS or not g.get("key"):
            raise HTTPException(400, "无效的候选")
        p = ws.audio(d, c.value, g["key"])
        if not engine.valid(p):
            raise HTTPException(400, "音频缺失或损坏")
        selected = c.value
        if selected == "previews":
            selected = "clips"
            ws.save(ws.audio(d, "clips", g["key"]), p.read_bytes())
        g.update(choice=selected, manual=True)
    else:
        raise HTTPException(400, "未知操作")
    ws.save_groups(d, groups)


@app.post("/api/task/{name}/{lang}")
def action(name: str, lang: str, c: Command):
    with jobs.lock:
        d, t = track(name, lang)
        op = c.action
        if op in ("pause", "cancel", "up", "down", "resume"):
            if t["operation"] == "missing":
                raise HTTPException(400, "请重新上传字幕")
            jobs.control(name, lang, op)
            return {}
        jobs.idle(name, lang)
        if c.revision is not None and t["revision"] != c.revision:
            raise HTTPException(409, "任务已更新，请刷新后重试")
        if t["status"] == "paused":
            raise HTTPException(409, "请先继续或停止已暂停的任务")
        if op == "group":
            if t["operation"] == "missing":
                raise HTTPException(400, "请重新上传字幕")
            enqueue_group(name, lang, d, t)
            return {}
        if not t["grouped"]:
            raise HTTPException(400, "请先完成分组")
        groups = ws.load(d / "groups.json")
        if c.index >= len(groups):
            raise HTTPException(400, "句组不存在")
        changes = dict(revision=t["revision"] + 1)
        if c.settings:
            if c.settings.voice not in voices():
                raise HTTPException(400, "音色无效")
            settings = c.settings.model_dump()
            old = t["settings"]
            if old["voice"] != settings["voice"]:
                for g in groups:
                    if not g["voice"]:
                        invalidate(d, g)
                ws.save_groups(d, groups)
            if any(old[k] != v for k, v in settings.items() if k != "threshold"):
                changes.update(dirty=True)
            elif old["threshold"] != settings["threshold"] and not t.get("dirty", True):
                report_path = d / (
                    "original-alignment.json"
                    if t.get("output_source") == "original"
                    else "alignment.json"
                )
                report = ws.load(report_path, [])
                for r in report:
                    r["level"] = (
                        engine.severity(r["offset"], settings["threshold"])
                        if settings["mode"] == "natural"
                        else 0
                    )
                ws.save(report_path, report)
            changes.update(settings=settings)
        if op not in ("render", "preview", "regenerate", "settings"):
            edit(d, groups, c)
            if op in ("merge", "edit", "split"):
                changes.update(has_groups=True)
            changes.update(
                dirty=True,
                status="ready",
                pending=None,
                error="",
                done=len(groups),
                total=len(groups),
            )
        jobs.update(name, lang, **changes)
        if op in ("render", "preview", "regenerate"):
            indices = (
                []
                if op == "render"
                else (
                    list(range(min(3, len(groups))))
                    if op == "preview" and c.flag
                    else [c.index]
                )
            )
            jobs.enqueue(
                name, lang, op, indices=indices, version=op == "render" and c.flag
            )
        return {}


@app.get("/api/file/{name}/{lang}/{kind}")
def download(
    name: str,
    lang: str,
    kind: str,
    index: int = 0,
    source: Literal["original", "groups"] = "groups",
):
    d, t = track(name, lang)
    if kind == "output" and t.get("output"):
        p = ws.inside(ws.output(name), ws.output(name) / ws.check_name(t["output"]))
    elif kind in ("groups", "aligned"):
        if not t["grouped"] or (kind == "aligned" and t.get("dirty", True)):
            raise HTTPException(409, "请先重新生成")
        p = d / (
            "original-aligned.srt"
            if kind == "aligned" and t.get("output_source") == "original"
            else kind + ".srt"
        )
    elif kind in ws.KINDS:
        groups = ws.load(
            d / ("original.json" if source == "original" else "groups.json"), []
        )
        if not 0 <= index < len(groups) or not groups[index].get("key"):
            raise HTTPException(404, "尚未生成")
        p = ws.audio(d, kind, groups[index]["key"])
    else:
        raise HTTPException(404)
    if not p.is_file():
        raise HTTPException(404, "文件不存在")
    return FileResponse(p, filename=p.name)


@app.get("/api/batch.zip")
def archive(items: str):
    try:
        keys = json.loads(items)
        if (
            not isinstance(keys, list)
            or not keys
            or not all(
                isinstance(pair, list)
                and len(pair) == 2
                and all(isinstance(s, str) for s in pair)
                for pair in keys
            )
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "任务列表无效")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as handle:
        path = Path(handle.name)
    try:
        with zipfile.ZipFile(path, "w") as z:
            for name, lang in dict.fromkeys(map(tuple, keys)):
                item = download(name, lang, "output")
                z.write(item.path, item.filename)
        return FileResponse(
            path,
            filename="声轨.zip",
            background=BackgroundTask(path.unlink, missing_ok=True),
        )
    except Exception:
        path.unlink(missing_ok=True)
        raise


@app.post("/api/manage")
def manage(name: str, kind: str, confirm: bool = False):
    with jobs.lock:
        if kind in ("root", "runs", "outputs"):
            p = (
                ws.DATA
                if kind == "root"
                else ws.folder(name)
                if kind == "runs"
                else ws.output(name)
            )
            if not p.is_dir():
                raise HTTPException(404, "目录尚未生成")
            os.startfile(str(p))
            return {}
        jobs.idle(name)
        return dict(size=ws.cleanup(name, kind, confirm))


@app.post("/api/voice")
def change_voice(name: str, lang: str = "", label: str = ""):
    with jobs.lock:
        if name not in voices():
            raise HTTPException(404)
        defaults = ws.defaults()
        if lang in ws.LANGS:
            defaults[lang] = name
        else:
            if jobs.active or jobs.waiting:
                raise HTTPException(409, "队列空闲后可重命名")
            src = voices()[name]
            if src.parent != CUSTOM:
                raise HTTPException(400, "只可重命名自定义音色")
            new = ws.check_name(label.strip()) + ".wav"
            if new.casefold() in {v.casefold() for v in voices()}:
                raise HTTPException(409, "已有同名音色")
            src.rename(CUSTOM / new)
            for task, data in ws.tasks():
                for language, t in data["tracks"].items():
                    if t["settings"]["voice"] == name:
                        t["settings"]["voice"] = new
                    d = ws.folder(task, language)
                    for file in (
                        "groups.json",
                        "previous.json",
                        "grouping.json",
                        "original.json",
                    ):
                        obj = ws.load(d / file)
                        if obj:
                            for g in obj["groups"] if isinstance(obj, dict) else obj:
                                if g["voice"] == name:
                                    g["voice"] = new
                            ws.save(d / file, obj)
                ws.save(ws.folder(task) / "run.json", data)
            defaults = {k: new if v == name else v for k, v in defaults.items()}
        ws.save(CUSTOM / "defaults.json", defaults)
        return {}


@app.on_event("startup")
def startup():
    jobs.recover()


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


def workbench_ready(port):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            connection.request("GET", "/api/version")
            response = connection.getresponse()

            return (
                response.status == 200
                and json.loads(response.read(1024)).get("version") == app.version
            )
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            time.sleep(0.15)
        finally:
            connection.close()
    return False


def launch(port, open_browser):
    import uvicorn

    os.environ["NO_PROXY"] = "localhost,127.0.0.1"
    url = f"http://127.0.0.1:{port}/"
    # Keep the socket reserved through Uvicorn startup, even for simultaneous clicks.
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10048, 10013):
                raise
            if not workbench_ready(port):
                print(
                    f"端口 {port} 已被占用或不可用，无法确认是字幕配音工作台。请检查端口或设置 DUBBING_PORT。"
                )
                return 1
            print(f"字幕配音工作台已运行，复用 {url}")
            if open_browser:
                open_page(url)
            return 0
        print(f"字幕配音工作台 {url}，请保留此窗口。")
        listener.listen()
        if open_browser:
            threading.Thread(target=open_page, args=(url,), daemon=True).start()
        config = uvicorn.Config(app, host="127.0.0.1", port=port)
        uvicorn.Server(config).run(sockets=[listener])
        return 0


def open_page(url):
    import webbrowser

    if not webbrowser.open(url):
        print(f"请在浏览器中打开 {url}")


if __name__ == "__main__":
    sys.exit(
        launch(
            int(os.environ.get("DUBBING_PORT", "7861")), "--open-browser" in sys.argv
        )
    )
