"""moark 命令行入口：参数树与分发。"""
from __future__ import annotations

import argparse
import http.client
import os
import sys

from . import __version__
from .client import ApiError
from .commands import account, api, audio, chat, compute, image, models, tasks, vector, video
from .context import parent_parser
from .errors import CliError

DESCRIPTION = """模力方舟（MoArk）命令行工具：在终端调用模力方舟的文本、图像、视频、语音与向量能力。

常用命令:
  moark login <令牌>            保存访问令牌
  moark models                  浏览可用模型
  moark chat -m <模型>          对话（流式，支持交互模式）
  moark image -m <模型>         生成图片
  moark video -m <模型>         生成视频（异步任务，自动轮询下载）
  moark tts / asr               语音合成 / 语音识别
  moark embed / rerank          向量化 / 重排
  moark task ...                管理异步任务
  moark compute ...             算力市场：创建/管理算力容器实例
  moark balance                 查询资源包余额
  moark api <METHOD> <PATH>     透传任意接口

运行 `moark <命令> --help` 查看各命令参数。
文档: https://moark.com/docs/openapi/v1
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="moark",
        description=DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[parent_parser()],
    )
    parser.add_argument("--version", action="version", version=f"moark {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    for module in (account, models, chat, image, video, audio, vector, tasks, compute, api):
        module.register(sub)
    return parser


def main(argv=None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parse_argv, remote_cmd = compute.split_exec_argv(raw_argv)
    parser = build_parser()
    args = parser.parse_args(parse_argv)
    if remote_cmd is not None:
        args.cmd = remote_cmd
    if getattr(args, "no_color", False):
        os.environ["NO_COLOR"] = "1"
    func = getattr(args, "func", None)
    if func is None:
        target = getattr(args, "_parser", None) or parser
        target.print_help()
        return 0
    try:
        result = func(args)
        return int(result) if isinstance(result, int) else 0
    except ApiError as exc:
        message = str(exc)
        if exc.status == 401 and "moark login" not in message:
            message += "（访问令牌无效或未配置：运行 moark login <令牌> 或设置 MOARK_API_KEY）"
        print(f"moark: 错误: {message}", file=sys.stderr)
        return 1
    except CliError as exc:
        print(f"moark: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        # 避免解释器退出时 flush stdout 再次报 BrokenPipeError
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except Exception:
            pass
        return 0
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
    except (OSError, http.client.HTTPException) as exc:
        print(f"moark: 错误: {exc}", file=sys.stderr)
        return 1
