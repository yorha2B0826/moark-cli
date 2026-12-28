"""参数解析、输入读取、输出路径等小工具。"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import sys
import time
import urllib.parse
from pathlib import Path

from .errors import CliError


def parse_params(items) -> dict:
    """解析 -P KEY=VALUE，值优先按 JSON 解析（数字/布尔/数组/对象），否则按字符串。"""
    out = {}
    for item in items or []:
        if "=" not in item:
            raise CliError(f"--param 需要 KEY=VALUE 格式：{item!r}")
        key, raw = item.split("=", 1)
        key = key.strip()
        if not key:
            raise CliError(f"--param 的 KEY 不能为空：{item!r}")
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        out[key] = value
    return out


def parse_headers(items) -> dict:
    headers = {}
    for item in items or []:
        if ":" not in item:
            raise CliError(f"--header 需要 'Name: Value' 格式：{item!r}")
        key, value = item.split(":", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise CliError(f"--header 的 NAME 不能为空：{item!r}")
        if any(ch in key or ch in value for ch in ("\r", "\n")):
            raise CliError("--header 的名称和值不能包含换行符")
        headers[key] = value
    return headers


def parse_query(items):
    pairs = []
    for item in items or []:
        if "=" not in item:
            raise CliError(f"--query 需要 KEY=VALUE 格式：{item!r}")
        key, value = item.split("=", 1)
        if not key:
            raise CliError(f"--query 的 KEY 不能为空：{item!r}")
        pairs.append((key, value))
    return pairs


def now_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def read_stdin_text() -> str:
    try:
        return sys.stdin.read()
    except Exception:
        return ""


def prompt_text(args_value, *, allow_stdin=True):
    """把位置参数解析为文本：支持多个词、'-' 和管道输入。"""
    if args_value:
        if len(args_value) == 1 and args_value[0] == "-":
            text = read_stdin_text() if allow_stdin else ""
            return text.rstrip("\n") if text else ""
        return " ".join(args_value)
    if allow_stdin and not sys.stdin.isatty():
        return read_stdin_text().rstrip("\n")
    return None


def write_file(path, data, *, encoding=None) -> Path:
    """写入输出文件，把常见 OSError 转成可读的 CliError。"""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if encoding is not None:
            path.write_text(data, encoding=encoding)
        else:
            path.write_bytes(data)
    except OSError as exc:
        raise CliError(f"无法写入文件 {path}：{exc.strerror or exc}") from None
    return path


def read_file_bytes(path) -> bytes:
    if str(path) == "-":
        return sys.stdin.buffer.read()
    try:
        return Path(path).expanduser().read_bytes()
    except OSError as exc:
        raise CliError(f"无法读取文件 {path}：{exc.strerror or exc}")


def read_text_file(path) -> str:
    try:
        return Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(f"无法读取文件 {path}：{exc.strerror or exc}")


def mime_for_path(path) -> str:
    ctype, _ = mimetypes.guess_type(str(path))
    return ctype or "application/octet-stream"


def is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def file_to_data_url(path_or_url: str) -> str:
    value = (path_or_url or "").strip()
    if value.startswith(("http://", "https://", "data:")):
        return value
    data = read_file_bytes(value)
    mime = mime_for_path(value)
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for n in range(1, 1000):
        candidate = path.with_name(f"{stem}-{n}{suffix}")
        if not candidate.exists():
            return candidate
    return path


def make_dest(dest, *, default_prefix, index, count, ext, stamp):
    """解析单个输出文件路径。dest 为目录时在其中生成文件名。"""
    ext = ext or ""
    auto_name = (
        f"{default_prefix}-{stamp}{ext}"
        if count == 1
        else f"{default_prefix}-{stamp}-{index + 1}{ext}"
    )
    if dest is None:
        return _unique_path(Path.cwd() / auto_name)
    raw = str(dest)
    directory = Path(os.path.expanduser(raw))
    if not directory.is_absolute():
        directory = Path.cwd() / directory
    is_dir = raw.endswith(("/", os.sep)) or directory.is_dir()
    if is_dir:
        directory.mkdir(parents=True, exist_ok=True)
        return _unique_path(directory / auto_name)
    if count == 1:
        return directory
    stem = directory.name
    if directory.suffix:
        stem = stem[: -len(directory.suffix)]
    return directory.with_name(f"{stem}-{index + 1}{ext}")
