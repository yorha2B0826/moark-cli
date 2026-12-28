"""image / image-edit：文生图与图片编辑。"""
from __future__ import annotations

import argparse
import os

from ..client import ApiError
from ..context import make_client, parent_parser
from ..errors import CliError
from ..files import save_refs
from ..ui import print_json
from ..util import (
    mime_for_path,
    parse_params,
    prompt_text,
    read_file_bytes,
)


def register(subparsers):
    p = subparsers.add_parser(
        "image",
        parents=[parent_parser()],
        help="文本生成图片",
        description="调用 /images/generations 生成图片并自动下载保存（支持 URL 或 b64_json）。",
        epilog=(
            "示例:\n"
            "  moark image -m flux-3-image-klein '赛博朋克猫' -o cat.png\n"
            "  moark image -m Kolors '水墨江南' --size 1024x1024 --count 4 -o ./out/\n"
            "  moark image -m flux-3-image-klein 'cat' --json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("prompt", nargs="*", help="图片描述；省略或传 - 时从标准输入读取")
    p.add_argument("-m", "--model", help="图像模型 ID（`moark models --type image` 查看）")
    p.add_argument("-o", "--output", metavar="PATH", help="输出文件或目录（默认生成 moark-image-<时间>.<扩展名>）")
    p.add_argument("-n", "--count", dest="n", type=int, help="生成数量")
    p.add_argument("--size", metavar="WxH", help="图片尺寸，如 1024x1024")
    p.add_argument("--quality", help="图片质量（模型相关）")
    p.add_argument("--output-format", metavar="FMT", help="输出格式，如 png/jpeg/webp")
    p.add_argument("--output-compression", type=int, metavar="N", help="输出压缩率（模型相关）")
    p.add_argument("--response-format", choices=["url", "b64_json"], help="返回格式（默认由服务端决定）")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON（不下载）")
    p.set_defaults(func=cmd_image)

    p = subparsers.add_parser(
        "image-edit",
        parents=[parent_parser()],
        help="图片编辑（图生图）",
        description="调用 /images/edits 上传原图（及可选掩膜）进行编辑。",
        epilog=(
            "示例:\n"
            "  moark image-edit -m Kolors -i cat.png '改成水彩风格' -o cat-watercolor.png\n"
            "  moark image-edit -m dreamo -i face.png -i style.png '融合风格'\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("prompt", nargs="*", help="编辑提示词（可留空执行无提示重绘）")
    p.add_argument("-m", "--model", help="模型 ID（`moark models --type image` 查看）")
    p.add_argument("-i", "--image", action="append", metavar="PATH|URL", help="输入图片（本地文件或 URL），可重复")
    p.add_argument("--mask", metavar="PATH", help="掩膜 PNG（透明通道为编辑区域，分辨率需与原图一致）")
    p.add_argument("-o", "--output", metavar="PATH", help="输出文件或目录")
    p.add_argument("--size", metavar="WxH", help="输出尺寸，如 1024x1024")
    p.add_argument("-n", "--count", dest="n", type=int, help="生成数量")
    p.add_argument("--response-format", choices=["url", "b64_json"], help="返回格式")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON（不下载）")
    p.set_defaults(func=cmd_image_edit)


def _require_media_model(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type image` 查看）")
    return args.model


def _image_refs(data):
    refs = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        if item.get("b64_json"):
            refs.append(("b64", item["b64_json"]))
        elif item.get("url"):
            refs.append(("url", item["url"]))
        elif item.get("image"):
            value = str(item["image"])
            if value.startswith(("http://", "https://")):
                refs.append(("url", value))
            elif value.startswith("data:") and ";base64," in value:
                refs.append(("b64", value.split(";base64,", 1)[1]))
            elif value:
                refs.append(("b64", value))
    if not refs:
        raise ApiError("接口返回中没有图片数据（url / b64_json）")
    return refs


def cmd_image(args):
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    model = _require_media_model(args)
    prompt = prompt_text(args.prompt)
    if not prompt:
        raise CliError("缺少提示词：moark image -m <模型> '描述'")
    if args.n is not None and args.n < 1:
        raise CliError("--count 必须大于 0")
    client = make_client(args, require_auth=True)
    body = {"model": model, "prompt": prompt}
    if args.n is not None:
        body["n"] = args.n
    if args.size:
        body["size"] = args.size
    if args.quality:
        body["quality"] = args.quality
    if args.output_format:
        body["output_format"] = args.output_format
    if args.output_compression is not None:
        body["output_compression"] = args.output_compression
    if args.response_format:
        body["response_format"] = args.response_format
    body.update(parse_params(args.param))
    response = client.request("POST", "/images/generations", json_body=body).json()
    if args.json:
        print_json(response)
        return 0
    data = response.get("data") if isinstance(response, dict) else None
    saved = save_refs(
        client,
        _image_refs(data),
        args.output,
        prefix="moark-image",
        default_ext=".png",
    )
    for path in saved:
        print(path)
    return 0


def cmd_image_edit(args):
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    model = _require_media_model(args)
    prompt = prompt_text(args.prompt)
    if prompt is None:
        prompt = ""
    if args.n is not None and args.n < 1:
        raise CliError("--count 必须大于 0")
    images = list(args.image or [])
    if not images:
        raise CliError("缺少输入图片：使用 -i <文件或URL>")
    client = make_client(args, require_auth=True)

    params = parse_params(args.param)
    if "image" in params or "mask" in params:
        raise CliError("请使用 -i/--image 和 --mask 传入图片，不要通过 -P 设置 image/mask")
    form = dict(params)
    form["model"] = model
    if prompt:
        form["prompt"] = prompt
    if args.size:
        form["size"] = args.size
    if args.n is not None:
        form["n"] = args.n
    if args.response_format:
        form["response_format"] = args.response_format

    files = []
    remote = [img for img in images if img.startswith(("http://", "https://", "data:"))]
    if remote:
        if len(images) > 1:
            raise CliError("不能混用图片 URL 与本地文件；多图请全部使用本地文件")
        form["image"] = remote[0]
    else:
        for image in images:
            data = read_file_bytes(image)
            files.append(("image", os.path.basename(image), data, mime_for_path(image)))
    if args.mask:
        mask = args.mask
        if mask.startswith(("http://", "https://", "data:")):
            form["mask"] = mask
        else:
            mask_data = read_file_bytes(mask)
            files.append(("mask", os.path.basename(mask), mask_data, "image/png"))

    response = client.request(
        "POST", "/images/edits", form=form, files=files
    ).json()
    if args.json:
        print_json(response)
        return 0
    data = response.get("data") if isinstance(response, dict) else None
    saved = save_refs(
        client,
        _image_refs(data),
        args.output,
        prefix="moark-image",
        default_ext=".png",
    )
    for path in saved:
        print(path)
    return 0
