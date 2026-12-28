"""账号相关命令：login / logout / config / balance。"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from ..client import ApiError, Client
from ..config import (
    config_path,
    get_api_key,
    get_base_url,
    load_config,
    mask_secret,
    normalize_key,
    save_config,
)
from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import paint, print_json, print_table


def register(subparsers):
    p = subparsers.add_parser(
        "login",
        parents=[parent_parser()],
        help="保存访问令牌",
        description=(
            "验证并保存模力方舟访问令牌到配置文件。\n"
            "令牌在 https://moark.com/dashboard/tokens 创建。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("token", nargs="?", help="访问令牌；省略时交互输入或从标准输入读取")
    p.add_argument("--no-verify", action="store_true", help="不调用接口验证令牌，直接保存")
    p.set_defaults(func=cmd_login)

    p = subparsers.add_parser(
        "logout", parents=[parent_parser()], help="删除已保存的访问令牌"
    )
    p.set_defaults(func=cmd_logout)

    p = subparsers.add_parser(
        "config",
        help="查看或修改配置",
        description="管理 ~/.config/moark/config.json 中的配置项。",
    )
    csub = p.add_subparsers(dest="config_command", metavar="<action>")
    sp = csub.add_parser("show", help="显示当前配置（令牌脱敏）")
    sp.add_argument("--json", action="store_true", help="以 JSON 输出")
    sp.set_defaults(func=cmd_config_show)
    sp = csub.add_parser(
        "set",
        help="设置配置项",
        description="配置项：api-key, base-url, model, system-prompt, reasoning-effort",
    )
    sp.add_argument("key", help="配置项名称")
    sp.add_argument("value", nargs="?", help="配置值；api-key 省略时交互输入")
    sp.set_defaults(func=cmd_config_set)
    sp = csub.add_parser("unset", help="清除配置项")
    sp.add_argument("key", help="配置项名称")
    sp.set_defaults(func=cmd_config_unset)
    sp = csub.add_parser("path", help="打印配置文件路径")
    sp.set_defaults(func=cmd_config_path)
    p.set_defaults(_parser=p)

    p = subparsers.add_parser(
        "balance", parents=[parent_parser()], help="查询资源包余额"
    )
    p.add_argument("--json", action="store_true", help="输出原始 JSON")
    p.set_defaults(func=cmd_balance)


def _warn_env_key():
    if os.environ.get("MOARK_API_KEY") or os.environ.get("GITEE_AI_API_KEY"):
        print(
            paint(
                "提示：环境变量 MOARK_API_KEY / GITEE_AI_API_KEY 已设置，运行时将优先于配置文件生效",
                "yellow",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )


def cmd_login(args):
    cfg = load_config()
    token = (args.token or getattr(args, "api_key", None) or "").strip()
    if not token:
        if not sys.stdin.isatty():
            token = sys.stdin.readline().strip()
        if not token:
            try:
                token = getpass.getpass("模力方舟访问令牌: ").strip()
            except (EOFError, KeyboardInterrupt):
                raise CliError("未提供访问令牌")
    if not token:
        raise CliError("未提供访问令牌")
    base_override = getattr(args, "base_url", None)
    timeout = getattr(args, "timeout", None)
    base = (base_override or get_base_url(cfg)).rstrip("/")
    if not args.no_verify:
        client = Client(base, api_key=token, timeout=float(timeout or 60.0))
        try:
            client.request("GET", "/tokens/packages/balance")
        except ApiError as exc:
            if exc.status == 401:
                raise CliError("令牌无效（401 Unauthorized），未保存") from None
            raise CliError(f"验证令牌失败：{exc}") from None
    cfg["api_key"] = token
    if base_override:
        cfg["base_url"] = base
    path = save_config(cfg)
    print(f"已保存访问令牌到 {path}")
    _warn_env_key()
    return 0


def cmd_logout(args):
    cfg = load_config()
    if not cfg.get("api_key"):
        print("未保存访问令牌")
        return 0
    cfg["api_key"] = None
    path = save_config(cfg)
    print(f"已删除访问令牌：{path}")
    _warn_env_key()
    return 0


def _config_json(cfg, path):
    key = get_api_key(cfg)
    if os.environ.get("MOARK_API_KEY") or os.environ.get("GITEE_AI_API_KEY"):
        source = "env"
    elif cfg.get("api_key"):
        source = "config"
    else:
        source = None
    return {
        "path": str(path),
        "api_key": mask_secret(key),
        "api_key_source": source,
        "base_url": get_base_url(cfg),
        "model": cfg.get("model"),
        "system_prompt": cfg.get("system_prompt"),
        "reasoning_effort": cfg.get("reasoning_effort"),
    }


def cmd_config_show(args):
    cfg = load_config()
    path = config_path()
    if args.json:
        print_json(_config_json(cfg, path))
        return 0
    info = _config_json(cfg, path)
    source_text = {"env": "环境变量", "config": "配置文件", None: "未配置"}[info["api_key_source"]]
    print(f"配置文件: {path}")
    print(
        f"访问令牌: {info['api_key'] or '(未配置)'}  （来源: {source_text}）"
    )
    base_note = "  （环境变量覆盖）" if os.environ.get("MOARK_BASE_URL") else ""
    print(f"基础地址: {info['base_url']}{base_note}")
    print(f"默认模型: {info['model'] or '(未设置)'}")
    print(f"系统提示: {info['system_prompt'] or '(未设置)'}")
    print(f"推理强度: {info['reasoning_effort'] or '(未设置)'}")
    return 0


def cmd_config_set(args):
    key = normalize_key(args.key)
    value = args.value
    if value is None:
        if key == "api_key":
            if not sys.stdin.isatty():
                value = sys.stdin.readline().strip()
            if not value:
                try:
                    value = getpass.getpass("模力方舟访问令牌: ").strip()
                except (EOFError, KeyboardInterrupt):
                    raise CliError("未提供配置值")
        else:
            raise CliError(f"缺少配置值：moark config set {args.key} <value>")
    if key == "base_url":
        value = value.rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise CliError("base-url 必须以 http:// 或 https:// 开头")
    if not value:
        raise CliError("配置值不能为空")
    cfg = load_config()
    cfg[key] = value
    path = save_config(cfg)
    shown = mask_secret(value) if key == "api_key" else value
    print(f"已设置 {key.replace('_', '-')} = {shown}（{path}）")
    if key == "api_key":
        _warn_env_key()
    return 0


def cmd_config_unset(args):
    key = normalize_key(args.key)
    cfg = load_config()
    if not cfg.get(key):
        print(f"配置项 {key.replace('_', '-')} 未设置")
        return 0
    cfg[key] = None
    path = save_config(cfg)
    print(f"已清除 {key.replace('_', '-')}（{path}）")
    return 0


def cmd_config_path(args):
    print(config_path())
    return 0


def _fmt_amount(value):
    if isinstance(value, (int, float)):
        return f"{value:.2f}"
    return "-" if value is None else str(value)


def cmd_balance(args):
    client = make_client(args, require_auth=True)
    data = client.request("GET", "/tokens/packages/balance").json()
    if args.json:
        print_json(data)
        return 0
    print(f"资源包总额: {_fmt_amount(data.get('total_amount'))}")
    print(f"已使用:     {_fmt_amount(data.get('used_amount'))}")
    print(f"可用余额:   {_fmt_amount(data.get('balance'))}")
    details = data.get("details") or []
    if details:
        print()
        rows = [
            [
                item.get("name") or "-",
                item.get("ident") or "-",
                _fmt_amount(item.get("amount")),
                _fmt_amount(item.get("balance")),
            ]
            for item in details
            if isinstance(item, dict)
        ]
        print_table(
            ["资源包", "编号", "总额", "余额"],
            rows,
            max_col_widths=[36, 28, 12, 12],
        )
    return 0
