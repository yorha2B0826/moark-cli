"""video：异步视频生成（提交任务 → 轮询 → 下载）。"""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..client import ApiError
from ..context import make_client, parent_parser
from ..errors import CliError
from ..files import extract_output_files, save_refs
from ..tasks import failure_detail, get_task_output, wait_task
from ..ui import paint, print_json
from ..util import is_url, mime_for_path, parse_params, prompt_text, read_file_bytes

EXAMPLES = """示例:
  moark video -m Wan2.2-T2V '一只猫在太空漫步' -o cat.mp4
  moark video -m Wan2.2-I2V --image first.png '镜头缓慢拉远' -o out.mp4
  moark video -m Wan2.2-T2V 'ship' --no-wait         # 仅提交，打印 task_id
  moark task wait <task_id> -o out.mp4                # 稍后继续等待并下载
"""


def register(subparsers):
    p = subparsers.add_parser(
        "video",
        parents=[parent_parser()],
        help="文本/图片生成视频（异步任务，自动轮询并下载）",
        description="提交异步视频生成任务，轮询状态直到完成，并下载结果到本地。",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("prompt", nargs="*", help="视频提示词；省略或传 - 时从标准输入读取")
    p.add_argument("-m", "--model", help="视频模型 ID（`moark models --type video` 查看）")
    p.add_argument("--image", metavar="PATH|URL", help="图生视频：首帧图片（本地文件或 URL）")
    p.add_argument("-o", "--output", metavar="PATH", help="输出文件或目录（默认 moark-video-<时间>.<扩展名>）")
    p.add_argument("--no-wait", action="store_true", help="只提交任务并打印 task_id，不等待结果")
    p.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="轮询间隔秒数（默认 5）")
    p.add_argument("--wait-timeout", type=float, default=1800.0, metavar="SEC", help="最长等待秒数（默认 1800）")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON（不下载）")
    p.set_defaults(func=cmd_video)


def cmd_video(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type video` 查看）")
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    if args.no_wait and args.output:
        raise CliError("-o 不能与 --no-wait 同时使用（请稍后用 `moark task wait <task_id> -o <文件>`）")
    prompt = prompt_text(args.prompt)
    if prompt is None:
        prompt = ""
    params = parse_params(args.param)
    client = make_client(args, require_auth=True)

    if args.image:
        image = args.image
        if is_url(image) or image.startswith("data:"):
            body = {"model": args.model, "prompt": prompt or ""}
            body["image_url"] = image
            body.update(params)
            response = client.request(
                "POST", "/async/videos/image-to-video", json_body=body
            ).json()
        else:
            form = {"model": args.model}
            if prompt:
                form["prompt"] = prompt
            form.update(params)
            data = read_file_bytes(image)
            files = [("image", os.path.basename(image), data, mime_for_path(image))]
            response = client.request(
                "POST", "/async/videos/image-to-video", form=form, files=files
            ).json()
    else:
        body = {"model": args.model}
        if prompt:
            body["prompt"] = prompt
        body.update(params)
        response = client.request(
            "POST", "/async/videos/generations", json_body=body
        ).json()

    task_id = response.get("task_id") if isinstance(response, dict) else None
    if not task_id:
        raise ApiError("接口未返回 task_id：" + json.dumps(response, ensure_ascii=False)[:300])

    if args.no_wait:
        if args.json:
            print_json(response)
        else:
            print(task_id)
            print(
                paint(
                    f"任务已提交；用 `moark task wait {task_id}` 等待并下载结果",
                    "dim",
                    stream=sys.stderr,
                ),
                file=sys.stderr,
            )
        return 0

    status = wait_task(client, task_id, interval=args.interval, timeout=args.wait_timeout)
    if status != "success":
        detail = failure_detail(client, task_id)
        raise CliError(f"任务 {task_id} {status}：{detail}；可用 `moark task show {task_id}` 查看记录")

    output = get_task_output(client, task_id)
    if args.json:
        print_json({"task_id": task_id, "status": status, "output": output})
        return 0
    refs = extract_output_files(output)
    if refs:
        saved = save_refs(
            client, refs, args.output, prefix="moark-video", default_ext=".mp4"
        )
        for path in saved:
            print(path)
    else:
        print_json(output)
    return 0
