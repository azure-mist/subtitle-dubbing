import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time
import wave

import httpx
import numpy as np
import soundfile as sf
from gradio_client import Client, handle_file

ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = ROOT / "Apps" / "IndexTTS"
BACKEND = "http://127.0.0.1:7860/"
RATE = 22050


def backend_config():
    try:
        config = httpx.get(BACKEND + "config", trust_env=False, timeout=3).json()
    except httpx.ConnectError:
        return None
    if "IndexTTS-2.5" not in config.get("title", ""):
        raise RuntimeError("7860 已被其他服务占用，请检查官方 IndexTTS 2.5")
    return config


class Synthesizer:
    def __init__(self):
        config = backend_config()
        if not config:
            process = subprocess.Popen(
                [str(ROOT / "Apps" / "IndexTTS-WebUI.cmd")], cwd=OFFICIAL,
                env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"},
            )
            for _ in range(150):
                time.sleep(2)
                config = backend_config()
                if config:
                    break
                if process.poll() is not None:
                    raise RuntimeError("官方服务启动失败，请查看控制台")
            if not config:
                raise RuntimeError("官方服务启动超时，请检查显存和 7860 端口")
        props = {c["id"]: c["props"] for c in config["components"]}
        endpoint = next(d for d in config["dependencies"] if d.get("api_name") == "gen_single")
        self.args = [props[i].get("value") for i in endpoint["inputs"]]
        if len(self.args) != 26:
            raise RuntimeError("官方服务参数与 v2.5.0 不匹配")
        self.client = Client(BACKEND, verbose=False, download_files=False)

    def render(self, text, lang, voice, path):
        args = self.args.copy()
        args[1:4] = [handle_file(str(voice)), text, lang.upper()]
        response = self.client.predict(*args, api_name="/gen_single")
        value = response["value"]
        source = Path(value["path"] if isinstance(value, dict) else value)
        if source.suffix.lower() != ".wav" or not source.is_file():
            raise RuntimeError("合成接口未返回本地 WAV 文件")
        info = sf.info(source)
        if info.frames == 0 or info.samplerate != RATE or info.channels != 1:
            raise RuntimeError("模型输出音频为空或格式异常")
        tmp = path.with_suffix(".part")
        shutil.copyfile(source, tmp)
        tmp.replace(path)


def cache_key(text, lang, voice, revision):
    identity = (text, lang, voice.name, voice.stat().st_mtime_ns, revision)
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def stretch(path, speed):
    if abs(speed - 1) < 0.0001:
        return sf.read(path, dtype="int16")[0]
    filters = []
    while speed > 2:
        filters.append("atempo=2")
        speed /= 2
    filters.append(f"atempo={speed:.8f}")
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-af", ",".join(filters),
         "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"],
        check=True, capture_output=True,
    )
    samples = np.frombuffer(result.stdout, dtype="<i2")
    if not len(samples):
        raise ValueError("变速后没有音频，请检查字幕时长")
    return samples


def frames(ms):
    return round(ms * RATE / 1000)


def silence(output, count):
    while count > 0:
        n = min(count, RATE)
        output.writeframesraw(bytes(n * 2))
        count -= n


def assemble(items, target, end_ms, limit, mode, stopped):
    # Absolute sample positions prevent rounding drift over long recordings.
    tmp = target.with_suffix(".partial")
    warnings = []
    cursor = 0
    with wave.open(str(tmp), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        for idx, (cue, path) in enumerate(items):
            if stopped():
                raise InterruptedError
            start = frames(cue.start)
            end = frames(cue.end)
            next_start = frames(items[idx+1][0].start) if idx+1 < len(items) else frames(end_ms)
            if mode == "free":
                position = cursor + (frames(200) if idx else 0)
                speed = 1
            else:
                position = max(cursor, start)
                boundary = next_start if mode == "natural" else min(next_start, end)
                available = max(1, boundary - position)
                speed = max(1, sf.info(path).frames / available)
                if mode == "natural":
                    speed = min(speed, limit)
                elif speed > 5:
                    raise ValueError(f"第 {cue.number} 条时间过短或与前句重叠，无法严格对齐")
            samples = stretch(path, speed)
            if mode == "strict" and len(samples) > available:
                # Compensate for atempo rounding without cutting off the final syllable.
                samples = np.interp(np.linspace(0, len(samples)-1, available),
                                    np.arange(len(samples)), samples).astype("<i2")
            silence(output, position - cursor)
            output.writeframesraw(samples.tobytes())
            cursor = position + len(samples)
            if mode == "natural" and (cursor > next_start + frames(25) or position > start + frames(25)):
                warnings.append(cue.number)
        if mode != "free":
            silence(output, frames(end_ms) - cursor)
    tmp.replace(target)
    return warnings
