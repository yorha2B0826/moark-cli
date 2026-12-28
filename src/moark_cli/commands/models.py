"""模型列表与能力查询：models / capabilities。"""
from __future__ import annotations

import argparse

from ..context import make_client, parent_parser
from ..ui import print_json, print_table

TYPE_ALIASES = {
    "chat": ["text2text"],
    "text": ["text2text"],
    "image": ["image"],
    "video": ["video"],
    "audio": ["text2speech", "speech2text"],
    "tts": ["text2speech"],
    "speech": ["text2speech"],
    "asr": ["speech2text"],
    "embed": ["embeddings"],
    "embedding": ["embeddings"],
    "rerank": ["rerank"],
    "3d": ["3d"],
    "ocr": ["ocr", "doc2md"],
    "moderation": ["moderation"],
    "music": ["text2music"],
    "translate": ["translate"],
    "systemone": ["systemone"],
    "search": ["web_search"],
}


def register(subparsers):
    p = subparsers.add_parser(
        "models",
        parents=[parent_parser()],
        help="列出可用模型",
        description="列出模力方舟模型广场的模型，可按关键字、类型、厂商过滤。无需令牌也可查询公开列表。",
        epilog=(
            "示例:\n"
            "  moark models\n"
            "  moark models --type image\n"
            "  moark models kimi\n"
            "  moark models --type chat --long\n"
            "  moark models --json | jq -r '.data[].id'\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("query", nargs="?", help="在模型 ID、厂商、简介、能力中搜索的关键字")
    p.add_argument("-t", "--type", dest="types", metavar="TYPE", help="按类型过滤：chat/image/video/audio/tts/asr/embed/rerank/ocr/3d/moderation/music/translate（可逗号分隔）")
    p.add_argument("--vendor", metavar="NAME", help="按厂商过滤（如 deepseek、qwen）")
    p.add_argument("--limit", type=int, metavar="N", help="最多显示 N 个模型")
    p.add_argument("--long", action="store_true", help="显示简介与价格信息")
    p.add_argument("--json", action="store_true", help="输出原始 JSON（过滤后）")
    p.set_defaults(func=cmd_models)

    p = subparsers.add_parser(
        "capabilities",
        parents=[parent_parser()],
        help="列出模型的推理强度能力",
        description="查看文本对话模型支持的推理强度（reasoning effort）档位。",
    )
    p.add_argument("query", nargs="?", help="按模型 ID 过滤")
    p.add_argument("--limit", type=int, metavar="N", help="最多显示 N 个模型")
    p.add_argument("--json", action="store_true", help="输出原始 JSON")
    p.set_defaults(func=cmd_capabilities)


def _expand_types(raw):
    if not raw:
        return []
    tokens = []
    for part in raw.split(","):
        part = part.strip().lower()
        if not part:
            continue
        tokens.extend(TYPE_ALIASES.get(part, [part]))
    return tokens


def _matches_operation(op, tokens):
    haystack = " ".join(str(op.get(k, "")) for k in ("type", "path", "name")).lower()
    return any(token in haystack for token in tokens)


def _operation_names(ops):
    names = []
    for op in ops or []:
        name = op.get("name") or op.get("type")
        if name and name not in names:
            names.append(name)
    return names


def _format_op_price(op):
    unit = (op.get("unit_tag") or {}).get("name") or ""
    parts = []
    for key, label in (
        ("input_million_tokens_price", "输入"),
        ("output_million_tokens_price", "输出"),
    ):
        value = op.get(key)
        if value in (None, "", "0", "0.0", "0.0000", "0.00000000"):
            continue
        try:
            if float(value) == 0:
                continue
        except (TypeError, ValueError):
            pass
        parts.append(f"{label} {value}")
    if parts:
        return " / ".join(parts) + (f" / {unit}" if unit else "")
    price = op.get("price")
    if price not in (None, "", "0", "0.0", "0.0000", "0.00000000"):
        try:
            if float(price) == 0:
                return None
        except (TypeError, ValueError):
            pass
        return f"{price}" + (f" / {unit}" if unit else "")
    return None


def cmd_models(args):
    client = make_client(args)
    data = client.request("GET", "/models", query={"include_details": "true"}).json()
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = []
    tokens = _expand_types(args.types)
    query = (args.query or "").strip().lower()
    vendor = (args.vendor or "").strip().lower()
    filtered = []
    for model in items:
        if not isinstance(model, dict):
            continue
        ops = model.get("operations") or []
        if vendor and vendor not in str(model.get("owned_by", "")).lower() and vendor not in str(model.get("id", "")).lower():
            continue
        if tokens and not any(_matches_operation(op, tokens) for op in ops):
            continue
        if query:
            haystack = " ".join(
                str(model.get(k, ""))
                for k in ("id", "display_name", "owned_by", "description")
            ) + " " + " ".join(
                f"{op.get('name', '')} {op.get('type', '')}" for op in ops
            )
            if query not in haystack.lower():
                continue
        filtered.append(model)
    if args.limit is not None and args.limit > 0:
        filtered = filtered[: args.limit]

    if args.json:
        print_json({"object": "list", "data": filtered})
        return 0

    if args.long:
        if not filtered:
            print("没有匹配的模型")
            return 0
        for model in filtered:
            ops = model.get("operations") or []
            title = model.get("id", "")
            owner = model.get("owned_by")
            print(f"{title}" + (f"  [{owner}]" if owner else ""))
            names = _operation_names(ops)
            if names:
                print(f"  能力: {', '.join(names)}")
            prices = []
            for op in ops:
                formatted = _format_op_price(op)
                if formatted:
                    prices.append(f"{op.get('name') or op.get('type')}: {formatted}")
            if prices:
                print(f"  价格: {'; '.join(prices)}")
            description = (model.get("description") or "").strip()
            if description:
                print(f"  简介: {description}")
            print()
        return 0

    if not filtered:
        print("没有匹配的模型")
        return 0
    rows = []
    for model in filtered:
        rows.append(
            [
                model.get("id", ""),
                model.get("owned_by") or "-",
                ", ".join(_operation_names(model.get("operations"))) or "-",
            ]
        )
    print_table(["模型", "厂商", "能力"], rows, max_col_widths=[44, 16, 56])
    return 0


def cmd_capabilities(args):
    client = make_client(args)
    data = client.request("GET", "/models/capabilities", query={"type": "all"}).json()
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        models = []
    query = (args.query or "").strip().lower()
    if query:
        models = [
            m
            for m in models
            if isinstance(m, dict) and query in str(m.get("slug", "")).lower()
        ]
    if args.limit is not None and args.limit > 0:
        models = models[: args.limit]
    if args.json:
        print_json({"models": models})
        return 0
    if not models:
        print("没有匹配的模型")
        return 0
    rows = []
    for model in models:
        levels = [
            str(level.get("effort", ""))
            for level in model.get("supported_reasoning_levels") or []
            if isinstance(level, dict) and level.get("effort")
        ]
        rows.append(
            [
                model.get("slug", ""),
                model.get("display_name", ""),
                model.get("default_reasoning_level") or "-",
                "/".join(levels) or "-",
            ]
        )
    print_table(
        ["模型", "名称", "默认强度", "可选强度"],
        rows,
        max_col_widths=[38, 30, 10, 32],
    )
    return 0
