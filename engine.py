import struct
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
OFFICIAL = Path(os.environ.get("INDEXTTS_HOME", ROOT / "Apps" / "IndexTTS"))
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
            if not (ROOT / "Apps" / "IndexTTS-WebUI.cmd").is_file():
                raise RuntimeError("请启动本机 IndexTTS 2.5 WebUI（7860）")
            process = subprocess.Popen(
                [str(ROOT / "Apps" / "IndexTTS-WebUI.cmd")],
                cwd=OFFICIAL,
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
        endpoint = next(
            d for d in config["dependencies"] if d.get("api_name") == "gen_single"
        )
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


def cache_key(text, lang, digest, revision=""):
    identity = ("IndexTTS-2.5.0", text, lang, digest, revision)
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def valid(path):
    if not path.is_file():
        return False
    try:
        with wave.open(str(path), "rb") as f:
            n = f.getnframes()
            if not n or f.getparams()[:3] != (1, 2, RATE):
                return False
            pcm = f.readframes(n)
            return len(pcm) == n * 2 and np.any(np.frombuffer(pcm, dtype="<i2"))
    except (wave.Error, EOFError, OSError, ValueError, struct.error):
        return False


def stretch(path, speed):
    if abs(speed - 1) < 0.0001:
        return sf.read(path, dtype="int16")[0]
    filters = []
    while speed > 2:
        filters.append("atempo=2")
        speed /= 2
    filters.append(f"atempo={speed:.8f}")
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            str(path),
            "-af",
            ",".join(filters),
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "pipe:1",
        ],
        check=True,
        capture_output=True,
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


def severity(offset, threshold=500):
    return sum(abs(offset) > cut for cut in (200, threshold, 1000))


def render_slot(path, start, end, boundary, cursor, mode, limit, early, gap):
    size = sf.info(path).frames
    if mode == "free":
        position = cursor + (frames(200) if cursor else 0)
        return position, 1, stretch(path, 1)
    if mode == "strict":
        if cursor > start or end > boundary:
            raise ValueError("字幕时间重叠，无法严格对齐")
        position = start
        boundary = end
    else:
        # Consume only existing silence. Never shift the reference for the next cue.
        pause = min(frames(gap), max(0, start - cursor)) if cursor else 0
        earliest = max(cursor + pause, start - frames(early), 0)
        position = max(earliest, min(start, boundary - size))
    available = max(1, boundary - position)
    speed = max(1, size / available)
    if mode == "natural":
        speed = min(speed, limit)
    elif speed > 5:
        raise ValueError("严格对齐需超过 5 倍语速")
    samples = stretch(path, speed)
    if mode == "strict" and len(samples) > available:
        samples = np.interp(
            np.linspace(0, len(samples) - 1, available),
            np.arange(len(samples)),
            samples,
        ).astype("<i2")
    return position, speed, samples


def assemble(
    items,
    target,
    end_ms,
    limit,
    mode,
    stopped,
    *,
    early=500,
    gap=150,
    threshold=500,
    retry=None,
    report=None,
    progress=None,
):
    tmp = target.with_suffix(".partial")
    warnings = []
    cursor = 0
    try:
        with wave.open(str(tmp), "wb") as output:
            output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            for i, (cue, path) in enumerate(items):
                if stopped():
                    raise InterruptedError
                start, end = frames(cue.start), frames(cue.end)
                following = items[i + 1][0].start if i + 1 < len(items) else end_ms
                boundary = frames(following)
                if mode == "natural" and i + 1 < len(items):
                    boundary -= min(frames(gap), max(0, boundary - end))

                def slot(source):
                    return render_slot(
                        source, start, end, boundary, cursor, mode, limit, early, gap
                    )

                try:
                    best = slot(path)
                except ValueError as exc:
                    raise ValueError(f"第 {cue.number} 组：{exc}") from exc

                def score(result):
                    pos, speed, data = result
                    over = max(0, pos + len(data) - frames(following))
                    return max(0, pos - start) + over, speed, abs(pos - start)

                chosen = path
                if (
                    mode == "natural"
                    and retry
                    and best[0] + len(best[2]) > frames(following + threshold)
                ):
                    other = retry(i, path)
                    if other:
                        alt = slot(other)
                        if score(alt) < score(best):
                            best, chosen = alt, other
                position, speed, samples = best
                silence(output, position - cursor)
                output.writeframesraw(samples.tobytes())
                cursor = position + len(samples)
                if cursor > RATE * 86400:
                    raise ValueError("成品超过 24 小时，请拆分任务")

                def ms(n):
                    return round(n * 1000 / RATE)

                offset = ms(position - start)
                over = max(0, ms(cursor) - following)
                level = severity(offset, threshold) if mode == "natural" else 0
                if mode == "natural" and (level >= 2 or over > threshold):
                    warnings.append(cue.number)
                if report is not None:
                    report.append(
                        dict(
                            start=ms(position),
                            end=ms(cursor),
                            offset=offset,
                            level=level,
                            over=over,
                            speed=round(speed, 4),
                            duration=ms(sf.info(chosen).frames),
                            choice=chosen.parent.name,
                        )
                    )
                if progress:
                    progress(i + 1)
            if mode != "free":
                silence(output, frames(end_ms) - cursor)
        if stopped():
            raise InterruptedError
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return warnings
