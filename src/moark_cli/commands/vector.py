"""embed / rerank：向量化与重排。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import print_json, print_table
from ..util import parse_params, read_stdin_text, read_text_file


def register(subparsers):
    p = subparsers.add_parser(
        "embed",
        parents=[parent_parser()],
        help="文本向量化（embeddings）",
        description="调用 /embeddings 生成向量，输出原始 JSON（OpenAI 兼容格式）。",
        epilog=(
            "示例:\n"
            "  moark embed -m bge-m3 '你好世界'\n"
            "  moark embed -m bge-m3 '文本一' '文本二' '文本三'\n"
            "  cat lines.txt | moark embed -m bge-m3 --dimensions 512\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("input", nargs="*", help="输入文本；多个参数视为多条，省略时从标准输入或 --file 读取")
    p.add_argument("-m", "--model", help="向量模型 ID（`moark models --type embed` 查看）")
    p.add_argument("-f", "--file", metavar="PATH", help="从文件按行读取多条文本")
    p.add_argument("--dimensions", type=int, metavar="N", help="输出向量维度（模型支持时）")
    p.add_argument("--encoding-format", choices=["float", "base64"], help="向量编码格式")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON（默认行为）")
    p.set_defaults(func=cmd_embed)

    p = subparsers.add_parser(
        "rerank",
        parents=[parent_parser()],
        help="文本重排（rerank）",
        description="调用 /rerank 对候选文档按与查询的相关度排序。",
        epilog=(
            "示例:\n"
            "  moark rerank -m bge-reranker-v2-m3 '什么是量子纠缠' '文档1' '文档2' '文档3'\n"
            "  cat docs.txt | moark rerank -m bge-reranker-v2-m3 'query' --top-n 3\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("query", help="查询文本")
    p.add_argument("documents", nargs="*", help="候选文档；省略时从标准输入按行读取")
    p.add_argument("-m", "--model", help="重排模型 ID（`moark models --type rerank` 查看）")
    p.add_argument("-n", "--top-n", dest="top_n", type=int, metavar="N", help="只返回前 N 条")
    p.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析")
    p.add_argument("--json", action="store_true", help="输出原始 JSON")
    p.set_defaults(func=cmd_rerank)


def cmd_embed(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type embed` 查看）")
    inputs = list(args.input or [])
    from_file = False
    from_stdin = False
    if args.file:
        for line in read_text_file(args.file).splitlines():
            if line.strip():
                inputs.append(line.strip())
        from_file = True
    if not inputs and not sys.stdin.isatty():
        inputs = [line.strip() for line in read_stdin_text().splitlines() if line.strip()]
        from_stdin = True
    if not inputs:
        raise CliError("缺少输入文本：moark embed -m <模型> '文本'，或通过标准输入 / --file 提供")
    multi = from_file or from_stdin or len(inputs) > 1
    body = {"model": args.model, "input": inputs if multi else inputs[0]}
    if args.dimensions is not None:
        body["dimensions"] = args.dimensions
    if args.encoding_format:
        body["encoding_format"] = args.encoding_format
    body.update(parse_params(args.param))
    client = make_client(args, require_auth=True)
    response = client.request("POST", "/embeddings", json_body=body).json()
    print_json(response)
    return 0


def cmd_rerank(args):
    if not args.model:
        raise CliError("未指定模型：使用 -m <模型>（可用 `moark models --type rerank` 查看）")
    documents = list(args.documents or [])
    if not documents:
        if sys.stdin.isatty():
            raise CliError("缺少候选文档：moark rerank '查询' '文档1' '文档2'，或通过标准输入按行提供")
        documents = [line.strip() for line in read_stdin_text().splitlines() if line.strip()]
    if not documents:
        raise CliError("缺少候选文档")
    body = {"model": args.model, "query": args.query, "documents": documents}
    if args.top_n is not None:
        body["top_n"] = args.top_n
    body.update(parse_params(args.param))
    client = make_client(args, require_auth=True)
    response = client.request("POST", "/rerank", json_body=body).json()
    if args.json:
        print_json(response)
        return 0
    results = response.get("results") if isinstance(response, dict) else None
    if not isinstance(results, list):
        print_json(response)
        return 0
    rows = []
    for rank, item in enumerate(results, start=1):
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        score = item.get("relevance_score", item.get("score"))
        document = item.get("document")
        if isinstance(document, dict):
            text = document.get("text") or json.dumps(document, ensure_ascii=False)
        elif isinstance(document, str):
            text = document
        elif isinstance(index, int) and 0 <= index < len(documents):
            text = documents[index]
        else:
            text = ""
        score_text = f"{score:.4f}" if isinstance(score, (int, float)) else str(score)
        rows.append([str(rank), score_text, str(index), text])
    print_table(["#", "分数", "下标", "文档"], rows, max_col_widths=[4, 8, 6, 70])
    return 0
