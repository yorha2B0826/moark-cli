"""终端输出辅助：颜色、表格、JSON 打印、文件类型嗅探。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import unicodedata
from typing import Iterable, Optional, Sequence
from urllib.parse import urlparse

_COLOR_CODES = {
    "dim": "2",
    "bold": "1",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "gray": "90",
}


def color_enabled(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM", "") == "dumb":
        return False
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def paint(text, *styles, stream=None) -> str:
    if not styles or not color_enabled(stream):
        return text
    codes = ";".join(_COLOR_CODES.get(style, style) for style in styles)
    return f"\x1b[{codes}m{text}\x1b[0m"


def display_width(text) -> int:
    width = 0
    for ch in str(text):
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def truncate(text, max_width: int) -> str:
    text = str(text)
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    out = []
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            out.append(ch)
            continue
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if width + cw > max_width - 1:
            break
        out.append(ch)
        width += cw
    return "".join(out) + "…"


def pad(text, width: int) -> str:
    return str(text) + " " * max(0, width - display_width(text))


def terminal_width(default: int = 100) -> int:
    try:
        return shutil.get_terminal_size((default, 24)).columns
    except Exception:
        return default


def print_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[object]],
    *,
    max_col_widths: Optional[Sequence[Optional[int]]] = None,
    stream=None,
) -> None:
    stream = sys.stdout if stream is None else stream
    headers = [str(h) for h in headers]
    ncols = len(headers)
    data = []
    for row in rows:
        cells = ["" if cell is None else str(cell) for cell in row]
        if len(cells) < ncols:
            cells += [""] * (ncols - len(cells))
        data.append(cells[:ncols])

    caps = []
    for i in range(ncols):
        cap = None
        if max_col_widths and i < len(max_col_widths):
            cap = max_col_widths[i]
        caps.append(cap)

    widths = [display_width(h) for h in headers]
    for row in data:
        for i in range(ncols):
            w = display_width(row[i])
            if caps[i] is not None:
                w = min(w, caps[i])
            if w > widths[i]:
                widths[i] = w

    # 超出终端宽度时收缩最宽的列
    available = terminal_width() - 2 * (ncols - 1)
    excess = sum(widths) - available
    if excess > 0:
        for i in sorted(range(ncols), key=lambda idx: widths[idx], reverse=True):
            if excess <= 0:
                break
            floor = min(widths[i], max(display_width(headers[i]), 8))
            cut = min(widths[i] - floor, excess)
            widths[i] -= cut
            excess -= cut
        if excess > 0:
            for i in range(ncols - 1, -1, -1):
                if excess <= 0:
                    break
                cut = min(widths[i] - 2, excess)
                if cut > 0:
                    widths[i] -= cut
                    excess -= cut

    def fmt(value: str, idx: int) -> str:
        return pad(truncate(value, widths[idx]), widths[idx])

    header_line = "  ".join(
        paint(fmt(h, i), "bold", stream=stream) for i, h in enumerate(headers)
    )
    print(header_line, file=stream)
    for row in data:
        line = "  ".join(fmt(row[i], i) for i in range(ncols))
        print(line.rstrip(), file=stream)


def print_json(obj, stream=None) -> None:
    stream = sys.stdout if stream is None else stream
    print(json.dumps(obj, ensure_ascii=False, indent=2), file=stream)


_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-matroska": ".mkv",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/aac": ".aac",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "application/zip": ".zip",
    "application/octet-stream": "",
    "binary/octet-stream": "",
    "application/x-octet-stream": "",
}

_MAGIC_EXT = [
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"%PDF", ".pdf"),
    (b"ID3", ".mp3"),
    (b"fLaC", ".flac"),
    (b"OggS", ".ogg"),
]


def guess_extension(
    data: bytes = b"",
    content_type: Optional[str] = None,
    url: Optional[str] = None,
    default: str = "",
) -> str:
    """按 Content-Type、文件魔数、URL 后缀的顺序推断扩展名。"""
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        if ct in _MIME_EXT and _MIME_EXT[ct]:
            return _MIME_EXT[ct]
    data = data or b""
    for magic, ext in _MAGIC_EXT:
        if data.startswith(magic):
            return ext
    if len(data) >= 12:
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
        if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return ".wav"
        if data[4:8] == b"ftyp":
            return ".mov" if data[8:12] == b"qt  " else ".mp4"
        if data[:4] == b"\x1a\x45\xdf\xa3":
            return ".webm"
    if len(data) >= 2 and data[0] == 0xFF and data[1] in (0xFB, 0xF3, 0xF2):
        return ".mp3"
    if url:
        path = urlparse(url).path
        ext = os.path.splitext(path)[1].lower()
        if 1 < len(ext) <= 6 and all(ch.isalnum() or ch == "." for ch in ext):
            return ext
    return default


def human_size(num: Optional[int]) -> str:
    if num is None:
        return ""
    value = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
