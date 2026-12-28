"""api：任意接口透传（逃生舱）。"""
from __future__ import annotations

import argparse
import json
import sys

from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import print_json
from ..util import parse_headers, parse_query, read_stdin_text, read_text_file

EXAMPLES = """示例:
  moark api GET /models -q include_details=false
  moark api GET /tasks -q page=1 -q size=10
  moark api POST /messages -d '{"model":"...","max_tokens":256,"messages":[{"role":"user","content":"hi"}]}'
  moark api POST /translate -d @body.json
  moark api GET /tokens/packages/balance --raw | jq .
"""


def register(subparsers):
    p = subparsers.add_parser(
        "api",
        parents=[parent_parser()],
        help="调用任意接口（透传）",
        description="直接向模力方舟 API 发送 HTTP 请求，适合 CLI 尚未封装的接口或调试。",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("method", help="HTTP 方法，如 GET / POST / PUT / DELETE")
    p.add_argument("path", help="接口路径（相对基础地址，如 /tasks）或完整 URL")
    p.add_argument("-d", "--data", metavar="JSON|@FILE|-", help="JSON 请求体；@文件 读取文件，- 读取标准输入")
    p.add_argument("-H", "--header", action="append", metavar="NAME: VALUE", help="附加请求头，可重复")
    p.add_argument("-q", "--query", action="append", metavar="KEY=VALUE", help="查询参数，可重复")
    p.add_argument("--no-auth", action="store_true", help="不发送访问令牌")
    p.add_argument("--raw", action="store_true", help="原样输出响应体（不格式化 JSON）")
    p.set_defaults(func=cmd_api)


def cmd_api(args):
    client = make_client(args)
    if args.no_auth:
        client.api_key = None
    body = None
    if args.data is not None:
        if args.data == "-":
            text = read_stdin_text()
        elif args.data.startswith("@"):
            text = read_text_file(args.data[1:])
        else:
            text = args.data
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise CliError(f"请求体不是合法 JSON：{exc}")
    headers = parse_headers(args.header)
    query = parse_query(args.query)
    response = client.request(
        args.method,
        args.path,
        json_body=body,
        query=query or None,
        headers=headers or None,
    )
    if args.raw:
        sys.stdout.buffer.write(response.data)
        sys.stdout.buffer.flush()
        return 0
    if response.content_type == "application/json" or response.data[:1] in (b"{", b"["):
        try:
            print_json(json.loads(response.text()))
            return 0
        except ValueError:
            pass
    sys.stdout.buffer.write(response.data)
    sys.stdout.buffer.flush()
    return 0
