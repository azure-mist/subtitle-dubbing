import html
import re
from itertools import groupby

STAMP = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})"
TIMING = re.compile(rf"^{STAMP}\s*-->\s*{STAMP}(?:\s+.*)?$")
HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
LATIN = re.compile("[a-zA-Z]")
LABEL = re.compile(
    r"^\s*(?:\[?(zh|en|中文|英文|英语)\]?\s*[:：]\s*|\[(zh|en|中文|英文|英语)\]\s*)",
    re.I,
)


def milliseconds(parts):
    hours, minutes, seconds, ms = (int(n or 0) for n in parts)
    if minutes >= 60 or seconds >= 60:
        raise ValueError("时间码的分、秒须小于 60")
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + ms


def split_tracks(lines):
    tracks = {"zh": [], "en": []}
    for line in lines:
        line = re.sub(r"(?i)<br\s*/?>", "|", line)
        clean = html.unescape(re.sub(r"<[^>]+>|\{\\[^}]*\}", "", line)).strip()
        # Preserve embedded technical terms, e.g. “使用 Python 和 AI/ML”。
        clean = re.sub(
            r"(?<=[。！？])\s*(?=[A-Za-z])|(?<=[.!?])\s*(?=[\u3400-\u9fff])", "|", clean
        )
        for part in re.split(r"\s*[|｜]\s*|\s+[/／]\s+|\\[Nn]", clean):
            part = part.strip()
            tag = LABEL.match(part)
            if tag:
                lang = "zh" if (tag[1] or tag[2]).lower() in ("zh", "中文") else "en"
                part = part[tag.end() :]
            elif HAN.search(part):
                lang = "zh"
            elif LATIN.search(part):
                lang = "en"
            elif re.search(r"\d", part):
                for values in tracks.values():
                    values.append(part)
                continue
            else:
                continue
            if part:
                tracks[lang].append(part)
    return {k: " ".join(v) for k, v in tracks.items()}


def parse(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("gb18030")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    entries = []
    for block in re.split(r"\n[ \t]*\n+", text):
        lines = [s.strip() for s in block.splitlines()]
        if (
            lines[0].startswith(("WEBVTT", "NOTE ", "STYLE", "REGION"))
            and "-->" not in block
        ):
            continue
        positions = [i for i, s in enumerate(lines) if "-->" in s]
        if len(positions) != 1 or positions[0] > 1:
            raise ValueError(f"第 {len(entries) + 1} 段缺少时间码或段间空行")
        pos = positions[0]
        match = TIMING.fullmatch(lines[pos])
        if not match:
            raise ValueError(f"时间格式错误：{lines[pos][:70]}")
        start, end = milliseconds(match.groups()[:4]), milliseconds(match.groups()[4:])
        if end <= start or end > 86400000:
            raise ValueError(f"时间范围无效：{lines[pos][:70]}")
        entries.append((start, end, lines[pos + 1 :]))
    if not entries:
        raise ValueError("没有找到字幕")
    result = []
    for (start, end), group in groupby(
        sorted(entries, key=lambda e: e[:2]), lambda e: e[:2]
    ):
        lines = [line for entry in group for line in entry[2]]
        result.append(dict(start=start, end=end, **split_tracks(lines)))
    return result
