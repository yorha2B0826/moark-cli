"""task：异步任务管理（list / status / show / wait / result / cancel / quota）。"""
from __future__ import annotations

import argparse
import json

from ..context import make_client, parent_parser
from ..errors import CliError
from ..files import extract_output_files, save_refs
from ..tasks import (
    failure_detail,
    get_task_output,
    get_task_record,
    get_task_status,
    wait_task,
)
from ..ui import print_json, print_table


def register(subparsers):
    p = subparsers.add_parser(
        "task",
        help="管理异步任务（视频、异步图像、音频、3D 等）",
        description="查询、等待、取消异步任务并下载结果。",
    )
    sub = p.add_subparsers(dest="task_command", metavar="<action>")

    sp = sub.add_parser("list", parents=[parent_parser()], help="列出账号下的任务")
    sp.add_argument("--page", type=int, help="分页号")
    sp.add_argument("--size", type=int, help="每页数量")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_task_list)

    sp = sub.add_parser("status", parents=[parent_parser()], help="查询任务状态")
    sp.add_argument("task_id", help="任务 ID")
    sp.add_argument("--json", action="store_true", help="输出 JSON")
    sp.set_defaults(func=cmd_task_status)

    sp = sub.add_parser("show", parents=[parent_parser()], help="查看任务记录（含参数与输出）")
    sp.add_argument("task_id", help="任务 ID")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON（默认即 JSON）")
    sp.set_defaults(func=cmd_task_show)

    sp = sub.add_parser("wait", parents=[parent_parser()], help="等待任务完成并下载结果")
    sp.add_argument("task_id", help="任务 ID")
    sp.add_argument("-o", "--output", metavar="PATH", help="输出文件或目录")
    sp.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="轮询间隔秒数（默认 5）")
    sp.add_argument("--wait-timeout", type=float, default=1800.0, metavar="SEC", help="最长等待秒数（默认 1800）")
    sp.add_argument("--json", action="store_true", help="输出 JSON（不下载）")
    sp.set_defaults(func=cmd_task_wait)

    sp = sub.add_parser("result", parents=[parent_parser()], help="获取并下载任务结果")
    sp.add_argument("task_id", help="任务 ID")
    sp.add_argument("-o", "--output", metavar="PATH", help="输出文件或目录")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON（不下载）")
    sp.set_defaults(func=cmd_task_result)

    sp = sub.add_parser("cancel", parents=[parent_parser()], help="取消等待中或进行中的任务")
    sp.add_argument("task_id", help="任务 ID")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_task_cancel)

    sp = sub.add_parser("quota", parents=[parent_parser()], help="查询异步任务并发配额")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_task_quota)

    p.set_defaults(_parser=p)


def cmd_task_list(args):
    client = make_client(args, require_auth=True)
    query = {}
    if args.page is not None:
        query["page"] = args.page
    if args.size is not None:
        query["size"] = args.size
    data = client.request("GET", "/tasks", query=query or None).json()
    if args.json:
        print_json(data)
        return 0
    items = data.get("items") if isinstance(data, dict) else None
    if isinstance(items, dict):
        if "task_id" in items:
            items = [items]
        else:
            items = [value for value in items.values() if isinstance(value, dict)]
    if not isinstance(items, list) or not items:
        total = data.get("total") if isinstance(data, dict) else None
        print("暂无任务" + (f"（共 {total} 条）" if total else ""))
        return 0
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        price = item.get("price")
        currency = item.get("currency") or ""
        price_text = "-" if price is None else f"{price} {currency}".strip()
        rows.append(
            [
                item.get("task_id", ""),
                item.get("status", ""),
                item.get("created_at", ""),
                price_text,
            ]
        )
    print_table(
        ["任务 ID", "状态", "创建时间", "费用"],
        rows,
        max_col_widths=[36, 12, 26, 12],
    )
    return 0


def cmd_task_status(args):
    client = make_client(args, require_auth=True)
    status = get_task_status(client, args.task_id)
    if args.json:
        print(json.dumps(status, ensure_ascii=False))
    else:
        print(status)
    return 0


def cmd_task_show(args):
    client = make_client(args, require_auth=True)
    record = get_task_record(client, args.task_id)
    print_json(record)
    return 0


def _download_task_result(args, client):
    output = get_task_output(client, args.task_id)
    if args.json:
        print_json({"task_id": args.task_id, "status": "success", "output": output})
        return 0
    refs = extract_output_files(output)
    if refs:
        saved = save_refs(
            client, refs, args.output, prefix="moark-result", default_ext=""
        )
        for path in saved:
            print(path)
    else:
        print_json(output)
    return 0


def cmd_task_wait(args):
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    client = make_client(args, require_auth=True)
    status = wait_task(client, args.task_id, interval=args.interval, timeout=args.wait_timeout)
    if status != "success":
        detail = failure_detail(client, args.task_id)
        raise CliError(
            f"任务 {args.task_id} {status}：{detail}；可用 `moark task show {args.task_id}` 查看记录"
        )
    return _download_task_result(args, client)


def cmd_task_result(args):
    if args.json and args.output:
        raise CliError("--json 与 -o 不能同时使用")
    client = make_client(args, require_auth=True)
    return _download_task_result(args, client)


def cmd_task_cancel(args):
    client = make_client(args, require_auth=True)
    response = client.request("POST", f"/task/{args.task_id}/cancel").json()
    print_json(response)
    return 0


def cmd_task_quota(args):
    client = make_client(args, require_auth=True)
    data = client.request("GET", "/tasks/available-quota").json()
    if args.json or not isinstance(data, dict):
        print_json(data)
        return 0
    print(f"可用配额: {data.get('available')}")
    print(f"最大并发: {data.get('max_concurrency')}")
    return 0
