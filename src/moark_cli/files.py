"""从接口输出中提取文件（URL / Base64）并保存到本地。"""
from __future__ import annotations

import base64
import binascii
import json
from typing import List, Optional, Tuple

from .client import Client
from .errors import CliError
from .ui import guess_extension
from .util import make_dest, now_stamp, write_file

_B64_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\r\n-_")


def _looks_like_base64(value: str) -> bool:
    if len(value) < 64:
        return False
    sample = value[:512]
    return all(ch in _B64_CHARS for ch in sample)


def extract_output_files(output) -> List[Tuple[str, str]]:
    """递归扫描 output，返回 [("url", url) | ("b64", data), ...]，保持出现顺序并去重。"""
    found: List[Tuple[str, str]] = []
    seen = set()

    def add(kind: str, value: str):
        value = value.strip()
        if not value:
            return
        key = (kind, value)
        if key in seen:
            return
        seen.add(key)
        found.append(key)

    def walk(node, key=None):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, str(k))
        elif isinstance(node, list):
            for item in node:
                walk(item, key)
        elif isinstance(node, str):
            value = node.strip()
            if not value:
                return
            lowered_key = (key or "").lower()
            if lowered_key in ("get", "cancel"):
                return
            if value.startswith(("http://", "https://")):
                add("url", value)
            elif value.startswith("data:") and ";base64," in value:
                add("b64", value.split(";base64,", 1)[1])
            elif ("b64" in lowered_key or "base64" in lowered_key) and _looks_like_base64(value):
                add("b64", value)
            elif lowered_key in ("image", "file", "video", "audio") and _looks_like_base64(value):
                add("b64", value)

    walk(output)
    return found


def decode_base64(value: str) -> bytes:
    cleaned = "".join(value.split()).replace("-", "+").replace("_", "/")
    padding = (-len(cleaned)) % 4
    try:
        return base64.b64decode(cleaned + "=" * padding, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CliError(f"无法解码 Base64 数据：{exc}")


def fetch_ref(client: Client, kind: str, value: str):
    if kind == "url":
        data, content_type = client.download(value)
        ext = guess_extension(data[:64], content_type, value)
        return data, ext
    data = decode_base64(value)
    ext = guess_extension(data[:64], None, None)
    return data, ext


def save_refs(
    client: Client,
    refs: List[Tuple[str, str]],
    dest=None,
    *,
    prefix: str = "moark-output",
    default_ext: str = "",
    stamp: Optional[str] = None,
) -> List[str]:
    """下载/解码 refs 并按 dest 规则保存，返回保存路径列表。"""
    if not refs:
        return []
    stamp = stamp or now_stamp()
    saved = []
    count = len(refs)
    for index, (kind, value) in enumerate(refs):
        data, ext = fetch_ref(client, kind, value)
        ext = ext or default_ext or ".bin"
        path = make_dest(dest, default_prefix=prefix, index=index, count=count, ext=ext, stamp=stamp)
        write_file(path, data)
        saved.append(str(path))
    return saved


def save_output_files(
    client: Client,
    output,
    dest=None,
    *,
    prefix: str = "moark-output",
    default_ext: str = "",
) -> List[str]:
    return save_refs(
        client, extract_output_files(output), dest, prefix=prefix, default_ext=default_ext
    )


