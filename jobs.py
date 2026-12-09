"""One serial worker. Only metadata changes hold the queue lock."""

import shutil
import threading
from types import SimpleNamespace
import uuid

from fastapi import HTTPException
import engine
import grouping
import workspace as ws

lock = threading.RLock()
waiting = []
active = None
stop = None
session = None


def state(name, lang):
    return ws.load(ws.folder(name) / "run.json")["tracks"][lang]


def update(name, lang, **changes):
    with lock:
        path = ws.folder(name) / "run.json"
        data = ws.load(path)
        data["tracks"][lang].update(changes)
        ws.save(path, data)


def busy(name, lang=None):
    return any(
        key and key[0] == name and (lang is None or key[1] == lang)
        for key in [active, *waiting]
    )


def idle(name, lang=None):
    if busy(name, lang):
        raise HTTPException(409, "请先暂停该任务")


def enqueue(name, lang, operation, **options):
    with lock:
        idle(name, lang)
        key = (name, lang)
        update(
            *key,
            status="queued",
            operation=operation,
            options=options,
            error="",
            phase="等待",
        )
        waiting.append(key)
        if not active:
            advance()


def advance():
    global active, stop
    stop = None
    if not waiting:
        active = None
        return
    index = next(
        (i for i, key in enumerate(waiting) if state(*key)["operation"] == "group"), 0
    )
    active = waiting.pop(index)
    threading.Thread(target=worker, args=active, daemon=True).start()


def control(name, lang, action):
    global stop
    key = (name, lang)
    with lock:
        track = state(*key)
        if action == "resume":
            if track["status"] not in ("paused", "cancelled", "error", "interrupted"):
                raise HTTPException(409, "无需恢复")
            enqueue(*key, track["operation"], **track["options"])
        elif action in ("pause", "cancel"):
            status = "paused" if action == "pause" else "cancelled"
            if active == key:
                stop = status
                update(*key, phase="正在停止")
            elif key in waiting:
                waiting.remove(key)
                update(*key, status=status, phase="")
        elif action in ("up", "down") and key in waiting:
            i = waiting.index(key)
            waiting.pop(i)
            waiting.insert(max(0, i + (1 if action == "down" else -1)), key)


def recover():
    with lock:
        for name, data in ws.tasks():
            for lang, t in data["tracks"].items():
                if t["status"] in ("running", "queued") and not busy(name, lang):
                    update(
                        name, lang, status="interrupted", phase="上次意外退出，待继续"
                    )


def check():
    if stop:
        raise InterruptedError


def worker(name, lang):
    global session
    key = name, lang
    try:
        track = state(*key)
        update(*key, status="running")
        if track["operation"] == "group":
            if session is None:
                session = grouping.Session()
            group(name, lang, track, session)
            result = "ready"
        else:
            synthesize(name, lang, track)
            result = "done" if track["operation"] == "render" else "ready"
        update(*key, status=result, phase="", pending=None)
    except InterruptedError:
        update(*key, status=stop or "paused", phase="")
    except Exception as exc:
        update(
            *key, status="error", phase="", error=str(exc)[:400] or type(exc).__name__
        )
    finally:
        with lock:
            if session and not any(state(*k)["operation"] == "group" for k in waiting):
                if not session.close():
                    update(*key, notice="未能释放 Ollama，请检查本机显存")
                session = None
            advance()


def group(name, lang, track, model):
    directory = ws.folder(name, lang)
    rows = ws.load(directory / "rows.json")
    old = ws.load(directory / "previous.json")
    smart = track["smart"]
    keep, voices = grouping.reuse(old, rows, lang, smart, track["options"].get("reset"))
    checkpoint = directory / "grouping.json"
    groups = ws.load(checkpoint, [])
    count = sum(len(g["ids"]) for g in groups)
    update(
        name,
        lang,
        phase="智能分组" if smart else "逐条分组",
        done=count,
        total=len(rows),
    )

    def warn(message):
        update(name, lang, notice=message)

    for batch in grouping.generate(
        rows, lang, smart, model, check, warn, keep, voices, count
    ):
        groups.extend(batch)
        count += sum(len(g["ids"]) for g in batch)
        if (smart and len(batch) > 1) or count % 40 == 0 or count == len(rows):
            ws.save(checkpoint, groups)
            update(name, lang, done=count)
    for g in groups:
        g.setdefault("uid", uuid.uuid4().hex)
    ws.save_groups(directory, groups)
    current = {g.get("key") for g in groups}
    for p in (directory / "previews").glob("*.wav"):
        if p.stem not in current:
            ws.inside(directory, p).unlink(missing_ok=True)
    update(name, lang, grouped=True, done=len(groups), total=len(groups), dirty=True)
    checkpoint.unlink(missing_ok=True)
    (directory / "previous.json").unlink(missing_ok=True)


def synthesize(name, lang, t):
    directory = ws.folder(name, lang)
    groups = ws.load(directory / "groups.json")
    opts = t["options"]
    op = t["operation"]
    indices = opts.get("indices") or list(range(len(groups)))
    completed = opts.get("completed", 0) if op == "preview" else 0
    available = ws.voices()
    settings = t["settings"]
    digests = {}
    synth = None

    def progress(**changes):
        update(name, lang, **changes)

    def render(i, kind, force=False):
        nonlocal synth
        g = groups[i]
        voice = g["voice"] or settings["voice"]
        if voice not in available:
            raise ValueError("音色已失效，请重新选择")
        if voice not in digests:
            digests[voice] = ws.digest(available[voice])
        key = engine.cache_key(g["text"], lang, digests[voice], g["uid"])
        path = ws.audio(directory, kind, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if g.get("key") != key:
            g.update(key=key, choice="clips", manual=False)
        if not force and engine.valid(path):
            return path
        if not engine.valid(path):
            path.unlink(missing_ok=True)
        tmp = path.with_suffix(".pending.wav")
        tmp.unlink(missing_ok=True)
        progress(pending=[i, kind, key])
        preview = ws.audio(directory, "previews", key)
        if preview.exists() and not engine.valid(preview):
            preview.unlink(missing_ok=True)
        if kind == "clips" and not force and engine.valid(preview):
            shutil.copyfile(preview, tmp)
        else:
            if synth is None:
                synth = engine.Synthesizer()
            synth.render(g["text"], lang, available[voice], tmp)
        if not engine.valid(tmp):
            tmp.unlink(missing_ok=True)
            raise ValueError(f"第 {i + 1} 组生成的音频无效")
        tmp.replace(path)
        return path

    try:
        if t.get("pending"):
            idx, kind, key = t["pending"]
            p = ws.audio(directory, kind, key)
            p.with_suffix(".pending.wav").unlink(missing_ok=True)
            p.with_suffix(".pending.part").unlink(missing_ok=True)
            p.unlink(missing_ok=True)
            progress(pending=None)
        progress(
            phase="试听" if op == "preview" else "合成", total=len(indices), done=0
        )
        items = []
        for number, i in enumerate(indices, 1):
            check()
            g = groups[i]
            if op == "preview":
                render(i, "previews", number > completed)
                g["preview"] = g["key"]
            else:
                path = render(i, "clips", op == "regenerate")
                if op == "regenerate":
                    g.update(choice="clips", manual=True)
                    ws.audio(directory, "retries", g["key"]).unlink(missing_ok=True)
                if g.get("choice") == "retries":
                    alt = ws.audio(directory, "retries", g["key"])
                    if engine.valid(alt):
                        path = alt
                    else:
                        g.update(choice="clips", manual=False)
                        alt.unlink(missing_ok=True)
                items.append((SimpleNamespace(number=i + 1, **g), path))
            if op != "render" or number % 16 == 0:
                ws.save(directory / "groups.json", groups)
            if op == "preview":
                opts["completed"] = number
            progress(done=number, pending=None, options=opts)
        ws.save(directory / "groups.json", groups)
        if op != "render":
            if op == "regenerate":
                progress(dirty=True)
            return
        check()
        out = ws.output(name)
        out.mkdir(exist_ok=True, parents=True)
        target = out / f"{name}.{lang}.wav"
        if opts.get("version"):
            n = 2
            while target.exists():
                target = out / f"{name}.{lang}.{n:02}.wav"
                n += 1
        report = []
        progress(phase="对齐", done=0)

        def retry(i, original):
            check()
            if groups[i].get("manual") or original.parent.name == "retries":
                return None
            candidate = render(i, "retries")
            progress(pending=None)
            return candidate

        def tick(n):
            if n % 10 == 0 or n == len(items):
                progress(done=n)

        engine.assemble(
            items,
            directory / "mix.wav",
            t["end"],
            settings["limit"],
            settings["mode"],
            lambda: bool(stop),
            early=settings["early"],
            gap=settings["gap"],
            threshold=settings["threshold"],
            retry=retry,
            report=report,
            progress=tick,
        )
        for g, r in zip(groups, report):
            g["choice"] = r["choice"]
        ws.save(directory / "groups.json", groups)
        ws.save(directory / "alignment.json", report)
        ws.save(directory / "aligned.srt", grouping.srt(groups, report))
        (directory / "mix.wav").replace(target)
        note = out / "README.txt"
        ws.save(
            note,
            (note.read_text(encoding="utf8") if note.exists() else "")
            + f"{target.name}\n任务 ../../runs/{name}/{lang}/\n默认音色 {settings['voice']} · "
            f"{settings['mode']} · {settings['limit']}x · {len(groups)} 组 · "
            f"偏移警告 {sum(r['level'] >= 2 for r in report)} 组\n\n",
        )
        progress(output=target.name, dirty=False)
    finally:
        if synth is not None:
            synth.client.close()
