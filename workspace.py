"""Per-task storage, atomic metadata and contained file operations."""

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from fastapi import HTTPException
from engine import OFFICIAL, ROOT
from grouping import srt

DATA = Path(
    os.environ.get("DUBBING_WORKSPACE", ROOT / "Workspaces" / "subtitle-dubbing")
).resolve()
RUNS = DATA / "runs"
OUT = DATA / "outputs"
CUSTOM = DATA / "voices"
LANGS = ("zh", "en")
KINDS = ("clips", "previews", "retries")


def inside(base, path):
    if path.is_symlink() or (path.exists() and path.resolve() != path.absolute()):
        raise HTTPException(400, "不支持链接目录")
    if not path.resolve().is_relative_to(
        base.resolve()
    ) or not base.resolve().is_relative_to(DATA):
        raise HTTPException(400, "目录超出工作区")
    return path


def check_name(name):
    if (
        not name
        or len(name) > 140
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or name != name.strip(". ")
        or Path(name).is_reserved()
    ):
        raise HTTPException(400, "文件名无效")
    return name


def task_name(filename, course):
    base = re.sub(
        r"(?i)(?:[._-](?:zh|en|cn|ch|chs|cht|eng|hans|hant|中文|英文|中英|双语))+$",
        "",
        Path(filename).stem,
    )
    name = check_name("_".join(filter(None, [course.strip(), base or "字幕"])))
    if len(name) > 96:
        raise HTTPException(400, "请将任务名缩短到 96 个字符以内")
    return name


def folder(name, lang=None, exists=True):
    root = inside(RUNS, RUNS / check_name(name))
    if exists and not (root / "run.json").is_file():
        raise HTTPException(404, "找不到任务")
    if lang is None:
        return root
    if lang not in LANGS:
        raise HTTPException(400, "语言无效")
    return inside(root, root / lang)


def output(name):
    return inside(OUT, OUT / check_name(name))


def load(path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_bytes())


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        if isinstance(data, bytes):
            tmp.write_bytes(data)
        else:
            tmp.write_text(
                data if isinstance(data, str) else json.dumps(data, ensure_ascii=False),
                encoding="utf8",
            )
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def voices():
    choices = {p.name: p for p in sorted((OFFICIAL / "examples").glob("voice_*.wav"))}
    choices.update({p.name: inside(CUSTOM, p) for p in sorted(CUSTOM.glob("*.wav"))})
    return choices


def defaults():
    available = voices()
    custom = load(CUSTOM / "defaults.json", {})
    for lang, label in zip(LANGS, ("申鹤", "克洛琳德")):
        if custom.get(lang) not in available:
            custom[lang] = next(
                (name for name in available if label in name),
                "voice_03.wav"
                if "voice_03.wav" in available
                else next(iter(available), ""),
            )
    return custom


def tasks():
    for path in sorted(
        RUNS.glob("*/run.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True
    ):
        yield path.parent.name, load(inside(RUNS, path))


def save_groups(directory, groups):
    save(directory / "groups.json", groups)
    save(directory / "groups.srt", srt(groups))


def audio(directory, kind, key):
    if kind not in KINDS or not re.fullmatch("[0-9a-f]{64}", key):
        raise HTTPException(400, "音频参数无效")
    return inside(directory, directory / kind / (key + ".wav"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cleanup_targets(name, kind):
    root = folder(name)
    if kind in ("task", "all"):
        return [root] + ([output(name)] if kind == "all" else [])
    if kind not in (*KINDS, "intermediate"):
        raise HTTPException(400, "无效清理范围")
    if kind == "clips":
        raise HTTPException(400, "请使用中间音频清理")
    targets = []
    for lang in LANGS:
        directory = folder(name, lang)
        groups = load(directory / "groups.json", [])
        groups+=load(directory/"original.json",[])
        selected = {g.get("key") for g in groups if g.get("choice") == "retries"}
        for k in KINDS if kind == "intermediate" else [kind]:
            for path in (directory / k).glob("*.wav"):
                if kind != "retries" or path.stem not in selected:
                    targets.append(inside(directory, path))
    return targets


def cleanup(name, kind, confirm):
    targets = cleanup_targets(name, kind)
    size = sum(
        f.stat().st_size
        for p in targets
        if p.exists()
        for f in (p.rglob("*") if p.is_dir() else [p])
        if f.is_file()
    )
    if confirm:
        for path in targets:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
    return size
