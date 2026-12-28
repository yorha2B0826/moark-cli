"""tts / asr：语音合成与语音识别。"""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..client import ApiError
from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import guess_extension, print_json
from ..util import (
    make_dest,
    mime_for_path,
    now_stamp,
    parse_params,
    prompt_text,
    read_file_bytes,
    write_file,
)


def register(subparsers):
    p = subparsers.add_parser(
        "tts",
        parents=[parent_parser()],
        help="文本生成语音（TTS）",
        description="调用 /audio/speech 合成语音并保存为音频文件。",
        epilog=(
            "示例:\n"
            "  moark tts -m F5-TTS '你好，欢迎使用模力方舟' -o hello.mp3\n"
            "  moark tts -m CosyVoice2 'hello' -P voice=default -o hi.wav\n"
            "  echo 'long text' | moark tts -m F5-TTS -o out.mp3\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("text", nargs="*", help="要合成的文本；省略或传 - 时从标准输入读取")
    p.add_argument("-m", "--model", help="语音合成模型 ID（`moark models --type tts` 查看）")
    p.add_argument("-o", "--output", metavar="PATH", help="输出音频路径；- 表示写到标准输出（默认 moark-tts-<时间>.<扩展名>）")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，如 voice / response_format")
    p.set_defaults(func=cmd_tts)

    p = subparsers.add_parser(
        "asr",
        parents=[parent_parser()],
        help="语音识别（语音转文字）",
        description="上传音频文件调用 /audio/transcriptions 进行识别。",
        epilog=(
            "示例:\n"
            "  moark asr -m SenseVoiceSmall ./audio.mp3\n"
            "  moark asr -m SenseVoiceSmall ./audio.wav --language zh --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("file", help="音频文件路径（- 表示从标准输入读取）")
    p.add_argument("-m", "--model", help="语音识别模型 ID（`moark models --type asr` 查看）")
    p.add_argument("--language", metavar="LANG", help="语言代码，如 zh / en；留空自动检测")
    p.add_argument("-o", "--output", metavar="PATH", help="把识别文本写入文件")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加表单字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON")
    p.set_defaults(func=cmd_asr)


def cmd_tts(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type tts` 查看）")
    text = prompt_text(args.text)
    if not text:
        raise CliError("缺少要合成的文本：moark tts -m <模型> '文本' 或通过管道输入")
    client = make_client(args, require_auth=True)
    body = {"model": args.model, "input": text, "response_data_format": "blob"}
    body.update(parse_params(args.param))
    response = client.request("POST", "/audio/speech", json_body=body)
    data = response.data
    content_type = response.content_type
    url = None
    stripped = data[:1] in (b"{", b"[")
    if content_type == "application/json" or stripped:
        try:
            meta = json.loads(response.text())
        except ValueError:
            raise ApiError("语音合成返回了无法解析的 JSON")
        if isinstance(meta, dict) and meta.get("url"):
            url = meta["url"]
            data, dl_ct = client.download(url)
            content_type = dl_ct or content_type
        elif isinstance(meta, dict) and meta.get("error"):
            raise ApiError("语音合成失败：" + json.dumps(meta["error"], ensure_ascii=False))
        else:
            raise ApiError("语音合成返回中没有音频数据：" + response.text()[:200])

    if args.output == "-":
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return 0

    ext = guess_extension(data[:64], content_type, url, default=".mp3")
    path = make_dest(
        args.output,
        default_prefix="moark-tts",
        index=0,
        count=1,
        ext=ext,
        stamp=now_stamp(),
    )
    write_file(path, data)
    print(path)
    return 0


def cmd_asr(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type asr` 查看）")
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    client = make_client(args, require_auth=True)
    form = {"model": args.model}
    if args.language:
        form["language"] = args.language
    form.update(parse_params(args.param))
    files = []
    if args.file.startswith(("http://", "https://", "data:")):
        form["file"] = args.file
    else:
        data = read_file_bytes(args.file)
        if not data:
            raise CliError("音频文件为空")
        if args.file == "-":
            filename = "audio"
            content_type = "application/octet-stream"
        else:
            filename = os.path.basename(args.file)
            content_type = mime_for_path(filename)
        files = [("file", filename, data, content_type)]
    response = client.request("POST", "/audio/transcriptions", form=form, files=files).json()
    if args.json:
        print_json(response)
        return 0
    if not isinstance(response, dict):
        print_json(response)
        return 0
    text = response.get("text")
    if text is None:
        print_json(response)
        return 0
    if args.output and args.output != "-":
        path = make_dest(
            args.output,
            default_prefix="moark-asr",
            index=0,
            count=1,
            ext=".txt",
            stamp=now_stamp(),
        )
        write_file(path, text, encoding="utf-8")
        print(path)
    else:
        print(text)
    return 0
