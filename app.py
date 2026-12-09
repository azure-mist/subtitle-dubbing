import errno
import http.client
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import socket
import sys
import threading
import time
from typing import Literal
import uuid
import zipfile

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from captions import parse
from engine import OFFICIAL, ROOT, Synthesizer, assemble, backend_config, cache_key

WEB = Path(__file__).parent / "web"
DATA = Path(os.environ.get("DUBBING_WORKSPACE", ROOT / "Workspaces" / "subtitle-dubbing"))
CACHE = DATA / "clips"
CUSTOM = DATA / "voices"
app = FastAPI(docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
worker = ThreadPoolExecutor(max_workers=1)
events = {}
lock = threading.Lock()


@app.middleware("http")
async def local_only(request, call_next):
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse("仅允许本地同源请求", status_code=403)
    return await call_next(request)


def voices():
    choices = {p.name: p for p in sorted((OFFICIAL / "examples").glob("voice_*.wav"))}
    choices.update({p.name: p for p in sorted(CUSTOM.glob("*.wav"))})
    return choices


@app.get("/api/info")
def info():
    try:
        online = bool(backend_config())
    except Exception:
        online = False
    return dict(online=online, voices=list(voices()))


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
            ["ffmpeg", "-v", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0",
             "-t", "30", "-ac", "1", "-ar", "24000", "-f", "s16le", "pipe:1"],
            input=data, capture_output=True, timeout=40, check=True,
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


@app.post("/api/parse")
def preview(file: UploadFile):
    if Path(file.filename).suffix.lower() not in {".srt", ".vtt"}:
        raise HTTPException(400, "请选择 SRT 或 VTT 字幕")
    raw = file.file.read(8 * 1024**2 + 1)
    if len(raw) > 8 * 1024**2:
        raise HTTPException(400, "单个字幕文件最大 8 MB")
    try:
        return dict(name=file.filename, cues=parse(raw))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


class Cue(BaseModel):
    number: int = Field(gt=0)
    start: int = Field(ge=0)
    end: int = Field(le=86400000)
    text: str = Field(min_length=1, max_length=4000)
    voice: str
    revision: str = ""

    @model_validator(mode="after")
    def valid(self):
        if self.end <= self.start or not self.text.strip():
            raise ValueError("字幕时间或文本无效")
        return self


class Track(BaseModel):
    name: str
    cues: list[Cue] = Field(min_length=1)
    end: int = Field(gt=0, le=86400000)


class Batch(BaseModel):
    tracks: list[Track] = Field(min_length=1)
    lang: Literal["zh", "en"]
    mode: Literal["natural", "strict", "free"]
    limit: float = Field(ge=1, le=2)


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def directory(job):
    if not re.fullmatch("[a-f0-9]{32}", job) or not (DATA / job / "status.json").is_file():
        raise HTTPException(404, "找不到任务")
    return DATA / job


def run(folder, batch, state, cancel):
    status = folder / "status.json"
    synth = None
    available = voices()
    try:
        state["state"] = "running"
        CACHE.mkdir(parents=True, exist_ok=True)
        for track, result in zip(batch.tracks, state["files"]):
            try:
                items = []
                result["state"] = "running"
                for cue in track.cues:
                    if cancel.is_set():
                        raise InterruptedError
                    result["current"] = cue.number
                    write_json(status, state)
                    voice = available[cue.voice]
                    key = cache_key(cue.text, batch.lang, voice, cue.revision)
                    clip = CACHE / (key + ".wav")
                    if not clip.exists():
                        if synth is None:
                            synth = Synthesizer()
                        synth.render(cue.text, batch.lang, voice, clip)
                    items.append((cue, clip))
                    result["done"] += 1
                result["warnings"] = assemble(items, folder / result["output"], track.end,
                                               batch.limit, batch.mode, cancel.is_set)
                result["state"] = "done"
            except InterruptedError:
                result["state"] = "stopped"
                break
            except Exception as exc:
                result.update(state="error", error=str(exc)[:400] or type(exc).__name__)
                if synth is not None:
                    synth.client.close()
                synth = None
            write_json(status, state)
        completed = [r for r in state["files"] if r["state"] == "done"]
        if completed:
            with zipfile.ZipFile(folder / "batch.zip", "w") as archive:
                for result in completed:
                    archive.write(folder / result["output"], result["output"])
            state["zip"] = True
        state["state"] = "stopped" if cancel.is_set() else "done"
        if not cancel.is_set() and len(completed) < len(batch.tracks):
            state["state"] = "error"
    except Exception as exc:
        state.update(state="error", error=str(exc)[:400])
    finally:
        write_json(status, state)
        with lock:
            events.pop(folder.name, None)
        if synth is not None:
            synth.client.close()


@app.post("/api/jobs")
def submit(batch: Batch):
    available = voices()
    for track in batch.tracks:
        if any(c.voice not in available for c in track.cues):
            raise HTTPException(400, "音色已失效，请重新选择")
        if any(a.start > b.start for a, b in zip(track.cues, track.cues[1:])):
            raise HTTPException(400, "字幕时间顺序错误")
    job = uuid.uuid4().hex
    folder = DATA / job
    folder.mkdir(parents=True)
    results = [dict(name=t.name, output=f"{i:02d}-{safe_stem(t.name)}.{batch.lang}.wav",
                    total=len(t.cues), done=0, state="queued", warnings=[])
               for i, t in enumerate(batch.tracks, 1)]
    state = dict(id=job, state="queued", files=results, zip=False, lang=batch.lang)
    write_json(folder / "batch.json", batch.model_dump())
    write_json(folder / "status.json", state)
    with lock:
        events[job] = threading.Event()
        worker.submit(run, folder, batch, state, events[job])
    return {"id": job}


@app.post("/api/jobs/{job}/resume")
def resume(job: str):
    if status(job)["state"] not in ("stopped", "error"):
        raise HTTPException(400, "此任务无需继续")
    return submit(Batch.model_validate_json((directory(job) / "batch.json").read_bytes()))


@app.get("/api/jobs/{job}")
def status(job: str):
    state = json.loads((directory(job) / "status.json").read_text(encoding="utf-8"))
    with lock:
        if job not in events and state["state"] in ("queued", "running"):
            state["state"] = "stopped"
    return state


@app.post("/api/jobs/{job}/stop")
def stop(job: str):
    with lock:
        if job in events:
            events[job].set()
    return {"ok": True}


@app.get("/api/jobs/{job}/download/{index}")
def download(job: str, index: int):
    state = status(job)
    if index == -1 and state["zip"]:
        return FileResponse(directory(job) / "batch.zip", filename=f"配音-{job[:8]}.zip")
    if 0 <= index < len(state["files"]):
        result = state["files"][index]
        if result["state"] == "done":
            return FileResponse(directory(job) / result["output"], filename=result["output"])
    raise HTTPException(404, "音频尚未生成")


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")

def workbench_ready(port):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            connection.request("GET", "/")
            response = connection.getresponse()
            page = response.read(8192).decode("utf-8", errors="replace")
            return (response.status == 200 and "<title>声轨 · 字幕配音</title>" in page
                    and 'id="generate"' in page)
        except (OSError, http.client.HTTPException):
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
                print(f"端口 {port} 已被占用或不可用，无法确认是字幕配音工作台。请检查端口或设置 DUBBING_PORT。")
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
    sys.exit(launch(int(os.environ.get("DUBBING_PORT", "7861")), "--open-browser" in sys.argv))
