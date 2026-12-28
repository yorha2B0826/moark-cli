"""命令共享的上下文辅助：客户端构造、公共参数、模型解析。"""
from __future__ import annotations

import argparse
import os

from .client import Client
from .config import get_api_key, get_base_url, load_config
from .errors import CliError


def _positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"不是合法数字：{text!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return value


def parent_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--api-key",
        metavar="KEY",
        default=argparse.SUPPRESS,
        help="访问令牌（默认读取 $MOARK_API_KEY 或配置文件）",
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        default=argparse.SUPPRESS,
        help="API 基础地址（默认 https://api.moark.com/v1）",
    )
    parser.add_argument(
        "--timeout",
        type=_positive_float,
        metavar="SEC",
        default=argparse.SUPPRESS,
        help="HTTP 请求超时秒数（默认 180，须大于 0）",
    )
    parser.add_argument(
        "--no-color", action="store_true", default=argparse.SUPPRESS, help="禁用彩色输出"
    )
    return parser


def make_client(args, *, require_auth: bool = False) -> Client:
    cfg = load_config()
    key = getattr(args, "api_key", None) or get_api_key(cfg)
    if require_auth and not key:
        raise CliError(
            "未配置访问令牌：运行 `moark login <令牌>`、设置环境变量 MOARK_API_KEY，或使用 --api-key"
        )
    base = getattr(args, "base_url", None) or get_base_url(cfg)
    timeout = getattr(args, "timeout", None)
    timeout = float(timeout) if timeout is not None else 180.0
    return Client(base, api_key=key, timeout=timeout)


def resolve_model(args, *, allow_config: bool = True, hint: str = "moark models") -> str:
    model = getattr(args, "model", None)
    if not model and allow_config:
        cfg = load_config()
        model = os.environ.get("MOARK_MODEL") or cfg.get("model")
    if not model:
        raise CliError(f"未指定模型：使用 -m <模型>（可用 `{hint}` 查看）")
    return model
