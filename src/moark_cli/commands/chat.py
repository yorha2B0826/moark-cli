"""chat：单轮 / 流式 / 交互式对话。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ..client import ApiError
from ..config import load_config
from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import paint, print_json
from ..util import file_to_data_url, parse_params, prompt_text, read_text_file

EXAMPLES = """示例:
  moark chat -m DeepSeek-V3 "用一句话解释量子纠缠"
  echo "总结这段文字" | moark chat -m Qwen3-Max
  moark chat -m Qwen3-VL --image ./photo.png "图里有什么？"
  moark chat -m DeepSeek-V3 -i          # 多轮交互，/help 查看命令
  moark chat -m DeepSeek-V3 --json "hi" | jq -r '.choices[0].message.content'
"""


def register(subparsers):
    p = subparsers.add_parser(
        "chat",
        parents=[parent_parser()],
        help="终端对话（流式输出，支持多模态与交互模式）",
        description="调用 /chat/completions（OpenAI 兼容）与模型对话。默认流式输出，内容写到 stdout，思考过程写到 stderr。",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("prompt", nargs="*", help="提示词；省略或传 - 时从标准输入读取")
    p.add_argument("-m", "--model", help="模型 ID（默认取配置项 model / $MOARK_MODEL）")
    p.add_argument("-s", "--system", help="系统提示词")
    p.add_argument("--system-file", metavar="PATH", help="从文件读取系统提示词")
    p.add_argument("--image", action="append", metavar="PATH|URL", help="附带图片（本地文件或 URL），可重复")
    p.add_argument("--temperature", type=float, help="采样温度")
    p.add_argument("--top-p", type=float, help="top_p")
    p.add_argument("--max-tokens", type=int, help="最大生成 token 数")
    p.add_argument("--reasoning-effort", "--effort", dest="reasoning_effort", metavar="LEVEL", help="推理强度，如 low/medium/high（部分模型支持）")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析（如 -P top_k=20 -P enable_thinking=false）")
    p.add_argument("--no-stream", action="store_true", help="关闭流式输出")
    p.add_argument("--json", action="store_true", help="输出完整响应 JSON（非流式）")
    p.add_argument("--no-reasoning", action="store_true", help="不显示思考过程")
    p.add_argument("--show-reasoning", action="store_true", help="即使 stderr 不是终端也输出思考过程")
    p.add_argument("--usage", action="store_true", help="结束时输出 token 用量")
    p.add_argument("-i", "--interactive", action="store_true", help="交互式多轮对话")
    p.set_defaults(func=cmd_chat)


def _resolve_system(args, cfg):
    if args.system is not None and args.system_file:
        raise CliError("--system 与 --system-file 不能同时使用")
    if args.system_file:
        return read_text_file(args.system_file).strip()
    if args.system is not None:
        return args.system
    return cfg.get("system_prompt")


def _content_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for part in value:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(value)


def _print_usage(usage):
    if not isinstance(usage, dict):
        return
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    line = f"[tokens] 输入 {prompt} · 输出 {completion} · 合计 {total}"
    print(paint(line, "dim", stream=sys.stderr), file=sys.stderr)


def _base_body(args, cfg, model, stream):
    body = {"model": model, "stream": bool(stream)}
    if args.temperature is not None:
        body["temperature"] = args.temperature
    if args.top_p is not None:
        body["top_p"] = args.top_p
    if args.max_tokens is not None:
        body["max_tokens"] = args.max_tokens
    effort = args.reasoning_effort or cfg.get("reasoning_effort")
    if effort:
        body["reasoning_effort"] = effort
    body.update(parse_params(args.param))
    # -P 不能覆盖核心字段（否则请求模式与解析模式会不一致）
    body["model"] = model
    body["stream"] = bool(stream)
    body.pop("messages", None)
    return body


def _stream_once(client, body, *, show_reasoning, show_usage):
    got_text = False
    last_char = "\n"
    separator_needed = False
    usage = None
    collected = []
    saw_event = False
    finish_seen = False
    for obj in client.iter_sse("/chat/completions", body):
        if not isinstance(obj, dict):
            continue
        saw_event = True
        if obj.get("error") and not obj.get("choices"):
            err = obj["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise ApiError(f"接口返回错误：{message}")
        if obj.get("usage"):
            usage = obj["usage"]
        for choice in obj.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            if choice.get("finish_reason"):
                finish_seen = True
            delta = choice.get("delta") or choice.get("message") or {}
            if not isinstance(delta, dict):
                continue
            reasoning = delta.get("reasoning_content")
            if reasoning is None:
                reasoning = delta.get("reasoning")
            if isinstance(reasoning, str) and reasoning and show_reasoning:
                sys.stderr.write(paint(reasoning, "dim", stream=sys.stderr))
                sys.stderr.flush()
                separator_needed = True
            text = _content_text(delta.get("content"))
            if text:
                if separator_needed:
                    sys.stderr.write("\n")
                    sys.stderr.flush()
                    separator_needed = False
                collected.append(text)
                sys.stdout.write(text)
                sys.stdout.flush()
                got_text = True
                last_char = text[-1]
    if separator_needed:
        sys.stderr.write("\n")
        sys.stderr.flush()
    if not saw_event:
        raise ApiError("流式响应为空或提前结束")
    if got_text and last_char != "\n":
        sys.stdout.write("\n")
        sys.stdout.flush()
    if got_text and not finish_seen:
        print(
            paint("警告：响应流在完成前结束（未收到 finish_reason）", "yellow", stream=sys.stderr),
            file=sys.stderr,
        )
    if show_usage and usage:
        _print_usage(usage)
    return "".join(collected), usage


def _nonstream_once(client, body, *, want_json, show_reasoning, show_usage):
    response = client.request("POST", "/chat/completions", json_body=body).json()
    if want_json:
        print_json(response)
        return None, response.get("usage") if isinstance(response, dict) else None
    if not isinstance(response, dict) or not response.get("choices"):
        raise ApiError("响应中没有 choices：" + str(response)[:300])
    message = response["choices"][0].get("message") or {}
    text = _content_text(message.get("content"))
    reasoning = message.get("reasoning_content")
    if reasoning is None:
        reasoning = message.get("reasoning")
    if reasoning and show_reasoning:
        print(paint(str(reasoning), "dim", stream=sys.stderr), file=sys.stderr)
    if text:
        print(text)
    if show_usage and response.get("usage"):
        _print_usage(response["usage"])
    return text, response.get("usage")


def _user_content(prompt, images):
    if not images:
        return prompt
    parts = []
    if prompt:
        parts.append({"type": "text", "text": prompt})
    for image in images:
        parts.append({"type": "image_url", "image_url": {"url": file_to_data_url(image)}})
    return parts


def cmd_chat(args):
    cfg = load_config()
    client = make_client(args, require_auth=True)
    model = args.model or os.environ.get("MOARK_MODEL") or cfg.get("model")
    if not model:
        raise CliError(
            "未指定模型：使用 -m <模型>（`moark models --type chat` 查看），或运行 `moark config set model <模型>`"
        )
    system = _resolve_system(args, cfg)
    if args.interactive:
        if args.image:
            raise CliError("--image 仅支持单轮模式（请直接运行 moark chat --image ...）")
        if args.prompt:
            raise CliError("交互模式不接受提示词参数：直接运行 moark chat -i")
        if args.json:
            raise CliError("交互模式不支持 --json")
        if args.no_stream:
            raise CliError("交互模式不支持 --no-stream")
        return _repl(client, args, cfg, model, system)

    prompt = prompt_text(args.prompt)
    if prompt is None:
        raise CliError("缺少提示词：moark chat '你好'，或通过管道输入，或用 -i 进入交互模式")
    if prompt == "" and not args.image:
        raise CliError("缺少提示词（输入为空）")
    stream = not (args.no_stream or args.json)
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": _user_content(prompt, args.image)})
    body = _base_body(args, cfg, model, stream)
    body["messages"] = messages
    show_reasoning = (not args.no_reasoning) and (args.show_reasoning or sys.stderr.isatty())
    if stream:
        _stream_once(client, body, show_reasoning=show_reasoning, show_usage=args.usage)
    else:
        _nonstream_once(
            client,
            body,
            want_json=args.json,
            show_reasoning=show_reasoning,
            show_usage=args.usage,
        )
    return 0


def _repl(client, args, cfg, model, system):
    tty = sys.stdin.isatty()
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    if tty:
        print(paint(f"模力方舟对话 · {model}（/help 查看命令，/exit 退出）", "dim", stream=sys.stdout))
    while True:
        try:
            line = input(paint("› ", "bold", "cyan", stream=sys.stdout) if tty else "")
        except EOFError:
            break
        except KeyboardInterrupt:
            if tty:
                print()
                continue
            break
        text = line.strip()
        if not text:
            continue
        if text.startswith("/"):
            parts = text.split(None, 1)
            command = parts[0].lower()
            argument = parts[1].strip() if len(parts) > 1 else ""
            if command in ("/exit", "/quit", "/q"):
                break
            if command == "/help":
                print("/clear 清空历史  /model [名称] 查看/切换模型  /system [文本] 查看/设置系统提示  /exit 退出")
                continue
            if command == "/clear":
                messages = [m for m in messages if m.get("role") == "system"]
                print(paint("已清空对话历史", "dim", stream=sys.stdout))
                continue
            if command == "/model":
                if argument:
                    model = argument
                print(f"当前模型: {model}")
                continue
            if command == "/system":
                if argument:
                    if messages and messages[0].get("role") == "system":
                        messages[0]["content"] = argument
                    else:
                        messages.insert(0, {"role": "system", "content": argument})
                    print("已更新系统提示")
                else:
                    current = (
                        messages[0]["content"]
                        if messages and messages[0].get("role") == "system"
                        else "(未设置)"
                    )
                    print(f"系统提示: {current}")
                continue
            print(f"未知命令 {command}，输入 /help 查看可用命令")
            continue

        messages.append({"role": "user", "content": text})
        body = _base_body(args, cfg, model, True)
        body["messages"] = messages
        show_reasoning = (not args.no_reasoning) and (args.show_reasoning or sys.stderr.isatty())
        try:
            reply, _ = _stream_once(
                client, body, show_reasoning=show_reasoning, show_usage=args.usage
            )
        except CliError as exc:
            messages.pop()
            print(f"错误: {exc}", file=sys.stderr)
            continue
        messages.append({"role": "assistant", "content": reply})
    return 0
