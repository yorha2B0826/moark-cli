"""compute：算力市场（算力容器/实例）的型号、镜像、实例生命周期管理。"""
from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime

from ..client import ApiError, Client
from ..config import get_ssh_password, save_ssh_password, ssh_password_path
from ..context import make_client, parent_parser
from ..errors import CliError
from ..ui import paint, print_json, print_table
from ..util import parse_params

EXAMPLES = """示例:
  moark compute specs                                  # 查看算力型号与价格（目录，不含库存）
  moark compute stock                                  # 查看算力市场实时库存（可租/总数）
  moark compute images --zone gitee --spec-id 7        # 查看该型号可用镜像
  moark compute create --zone gitee --spec-id 7 --image <镜像标识符> --gpu-num 1
  moark compute list                                   # 查看实例
  moark compute passwd <实例ID>                        # 设置 SSH 密码（≥12 位且含大写字母）
  moark compute save-passwd <实例ID>                   # 仅把已有 SSH 密码保存到本机
  moark compute ssh <实例ID>                           # 打印 SSH 连接命令
  moark compute exec <实例ID> --start --stop -- python train.py   # 跑完自动关机，省费用
  moark compute connect <实例ID> --stop                # 交互式 SSH，退出后自动关机
  moark compute upload <实例ID> ./code.py /root/       # scp 上传
  moark compute download <实例ID> /data/result.txt ./  # scp 下载
  moark compute start <实例ID> --no-gpu                # 无卡开机
  moark compute stop <实例ID> | reboot <实例ID> | delete <实例ID> -y
  moark compute ports add <实例ID> 8080 8000
  moark compute jupyter <实例ID>
"""

STATUS_NAMES = {
    "running": "运行中",
    "pending": "等待中",
    "stopped": "已停止",
    "restarting": "重启中",
    "failed": "失败",
}
BILLING_NAMES = {
    "pay_as_you_go": "按量",
    "daily": "包日",
    "weekly": "包周",
    "monthly": "包月",
}


def register(subparsers):
    p = subparsers.add_parser(
        "compute",
        help="算力市场：创建与管理算力容器实例",
        description=(
            "模力方舟算力市场：查看算力型号/镜像，创建、启停、重启、销毁算力容器实例，"
            "设置 SSH 密码、查询 SSH/Jupyter 连接信息、管理公网 HTTP 端口。\n"
            "创建与开机（有卡/无卡）会产生费用；销毁实例不可恢复并会清除全部数据。"
        ),
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = p.add_subparsers(dest="compute_command", metavar="<action>")

    sp = sub.add_parser(
        "specs",
        parents=[parent_parser()],
        help="查看算力型号与价格",
        description="GET /compute/specs：列出各专区的 GPU/CPU 型号、显存、价格。",
    )
    sp.add_argument("--zone", metavar="ZONE", help="只显示指定专区（gitee/metax/enflame/iluvatar/suanjia/suanova 等）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_specs)

    sp = sub.add_parser(
        "stock",
        parents=[parent_parser()],
        help="查看算力市场实时库存（可租/总数）",
        description=(
            "读取算力市场网页使用的公开库存接口（非官方 OpenAPI），按型号汇总当前可租 GPU 数量，"
            "或用 --nodes 查看每个节点/产品明细。库存实时变化，仅作下单前参考。\n"
            "创建按量实例会预冻结 1 小时费用，余额不足时无法创建。"
        ),
    )
    sp.add_argument("-m", "--model", metavar="NAME", help="按型号或节点名过滤（子串，不区分大小写）")
    sp.add_argument("--available", action="store_true", help="只显示当前有货（可租数量 > 0）的产品")
    sp.add_argument("--nodes", action="store_true", help="显示每个节点/产品明细")
    sp.add_argument("--json", action="store_true", help="输出原始产品 JSON 列表")
    sp.set_defaults(func=cmd_compute_stock)

    sp = sub.add_parser(
        "images",
        parents=[parent_parser()],
        help="查看算力镜像列表",
        description="GET /compute/images：列出指定专区/型号可用的镜像。",
    )
    sp.add_argument("--zone", metavar="ZONE", help="算力专区")
    sp.add_argument("--spec-id", "--gpu-model-id", dest="gpu_model_id", type=int, metavar="ID", help="GPU 型号 ID（来自 compute specs）")
    sp.add_argument("--gpu-model", metavar="NAME", help="GPU 型号名称（未传 --spec-id 时使用）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_images)

    sp = sub.add_parser(
        "list",
        aliases=["ls"],
        parents=[parent_parser()],
        help="查看算力实例列表",
        description="GET /compute/instances：列出账号下的算力实例及状态。",
    )
    sp.add_argument("--ids", metavar="ID,ID", help="只查询指定实例（逗号分隔）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_list)

    sp = sub.add_parser(
        "show",
        parents=[parent_parser()],
        help="查看实例完整信息（含 ssh_props）",
        description="GET /compute/instances?ids=...：输出实例的完整 JSON 记录。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID（可用逗号分隔）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON（默认即 JSON）")
    sp.set_defaults(func=cmd_compute_show)

    sp = sub.add_parser(
        "ssh",
        parents=[parent_parser()],
        help="打印实例的 SSH 连接命令",
        description="从实例的 ssh_props 中解析并打印 ssh 连接命令。",
    )
    sp.add_argument("instance_id", help="实例 ID")
    sp.add_argument("--json", action="store_true", help="输出实例的 ssh_props 原始 JSON")
    sp.set_defaults(func=cmd_compute_ssh)

    sp = sub.add_parser(
        "create",
        parents=[parent_parser()],
        help="创建算力实例（下单租用）",
        description=(
            "POST /compute/instances：创建算力容器实例。\n"
            "需要 --zone、--image，以及 --spec-id 或 --gpu-model 之一。创建成功后实例处于 pending，"
            "可用 --wait 等待进入 running。"
        ),
    )
    sp.add_argument("--zone", required=True, metavar="ZONE", help="算力专区标识")
    sp.add_argument("--spec-id", "--gpu-model-id", dest="spec_id", type=int, metavar="ID", help="GPU 型号 ID（来自 compute specs，优先于 --gpu-model）")
    sp.add_argument("--gpu-model", metavar="NAME", help="GPU 型号名称")
    sp.add_argument("--gpu-num", type=int, metavar="N", help="GPU 数量（CPU 型号为 CPU 单元数），默认 1")
    sp.add_argument("--gpu-vram", type=int, metavar="GB", help="GPU 显存规格（GB）；CPU 型号可不传")
    sp.add_argument("-i", "--image", "--image-ident", dest="image", required=True, metavar="IDENT", help="镜像标识符（来自 compute images）")
    sp.add_argument("--count", type=int, metavar="N", help="创建实例数量，默认 1")
    sp.add_argument("--same-host", action="store_true", help="要求多个实例在同一台宿主机上（资源不足时可能失败）")
    sp.add_argument("--password", metavar="PW", help="实例 SSH 密码（可选；至少 12 位且含大写字母；也可稍后用 compute passwd 设置）")
    sp.add_argument("--wait", action="store_true", help="等待创建的实例进入 running 后打印 SSH 命令")
    sp.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="--wait 轮询间隔秒数（默认 5）")
    sp.add_argument("--wait-timeout", type=float, default=600.0, metavar="SEC", help="--wait 最长等待秒数（默认 600）")
    sp.add_argument("-P", "--param", action="append", metavar="KEY=VALUE", help="附加请求字段，值按 JSON 解析")
    sp.add_argument("--json", action="store_true", help="输出创建接口的原始 JSON")
    sp.set_defaults(func=cmd_compute_create)

    sp = sub.add_parser(
        "start",
        parents=[parent_parser()],
        help="开机（可无卡开机）",
        description="POST /compute/instances/start：启动已停止的按量实例；--no-gpu 表示无卡开机（低费率）。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID（多个用空格或逗号分隔）")
    sp.add_argument("--no-gpu", action="store_true", help="无 GPU 开机（仅 CPU/内存/存储，低费率）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_start)

    sp = sub.add_parser(
        "stop",
        aliases=["shutdown"],
        parents=[parent_parser()],
        help="关机（按量实例关机期间暂停计费，数据保留 36 小时）",
        description="POST /compute/instances/shutdown。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_stop)

    sp = sub.add_parser(
        "reboot",
        parents=[parent_parser()],
        help="重启实例（保留数据）",
        description="POST /compute/instances/reboot。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_reboot)

    sp = sub.add_parser(
        "delete",
        aliases=["destroy", "rm"],
        parents=[parent_parser()],
        help="销毁实例（不可恢复，清除全部数据）",
        description="POST /compute/instances/delete：立即停止计费并永久删除实例与全部数据，不可恢复。需 -y 确认（或终端交互确认）。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID")
    sp.add_argument("-y", "--yes", action="store_true", help="确认销毁（非交互环境必须提供）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_delete)

    sp = sub.add_parser(
        "passwd",
        aliases=["change-pass", "password"],
        parents=[parent_parser()],
        help="设置/修改实例 SSH 密码",
        description="POST /compute/instances/change-pass：设置 SSH 密码（至少 12 位，含至少一个大写字母）。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID")
    sp.add_argument("--password", metavar="PW", help="新密码；省略时交互输入（或从标准输入读取一行）")
    sp.add_argument("--no-save", action="store_true", help="不把新密码保存到本机凭据文件")
    sp.add_argument("--reboot", action="store_true", help="修改后自动重启实例并等待进入 running（新密码重启后生效）")
    sp.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="配合 --reboot：等待 running 的轮询间隔秒数（默认 5）")
    sp.add_argument("--wait-timeout", type=float, default=300.0, metavar="SEC", help="配合 --reboot：等待 running 的最长秒数（默认 300）")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_passwd)

    sp = sub.add_parser(
        "save-passwd",
        aliases=["remember-passwd"],
        parents=[parent_parser()],
        help="仅把 SSH 密码保存到本机（不调用接口）",
        description="把实例当前的 SSH 密码保存到本机凭据文件（0600），供 exec / connect / upload / download 使用。",
    )
    sp.add_argument("id", help="实例 ID")
    sp.add_argument("--password", metavar="PW", help="SSH 密码；省略时交互输入（或从标准输入读取一行）")
    sp.set_defaults(func=cmd_compute_save_passwd)

    sp = sub.add_parser(
        "exec",
        aliases=["run"],
        parents=[parent_parser()],
        help="通过 SSH 在实例上执行命令（可自动开关机）",
        description=(
            "通过 SSH 在实例上执行一条远端命令，远端退出码即本命令退出码。\n"
            "--start：实例已关机时先开机；--stop：命令结束（成功/失败/Ctrl-C）后自动关机，避免继续计费。\n"
            "SSH 密码取本机凭据（moark compute passwd / save-passwd）或环境变量 MOARK_SSH_PASSWORD。"
        ),
        epilog=(
            "示例:\n"
            "  moark compute exec <实例ID> --start --stop -- python train.py\n"
            "  cat local.py | moark compute exec <实例ID> -- python -\n"
            "  moark compute exec <实例ID> -- nvidia-smi\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sp.add_argument("id", help="实例 ID")
    sp.add_argument("--start", action="store_true", help="实例已关机时先开机（等待进入 running）")
    sp.add_argument("--no-gpu", action="store_true", help="配合 --start：无卡开机（低费率）")
    sp.add_argument("--stop", action="store_true", help="命令结束后自动关机（无论成功、失败还是 Ctrl-C）")
    sp.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="等待 running 的轮询间隔秒数（默认 5）")
    sp.add_argument("--wait-timeout", type=float, default=600.0, metavar="SEC", help="等待 running 的最长秒数（默认 600）")
    sp.set_defaults(func=cmd_compute_exec)

    sp = sub.add_parser(
        "connect",
        aliases=["shell"],
        parents=[parent_parser()],
        help="交互式 SSH 登录实例（退出后可自动关机）",
        description="打开交互式 SSH 会话。--stop 表示退出 SSH 后自动关机，避免忘记关机继续计费。",
    )
    sp.add_argument("id", help="实例 ID")
    sp.add_argument("--start", action="store_true", help="实例已关机时先开机")
    sp.add_argument("--no-gpu", action="store_true", help="配合 --start：无卡开机（低费率）")
    sp.add_argument("--stop", action="store_true", help="SSH 会话结束后自动关机")
    sp.add_argument("--interval", type=float, default=5.0, metavar="SEC", help="等待 running 的轮询间隔秒数（默认 5）")
    sp.add_argument("--wait-timeout", type=float, default=600.0, metavar="SEC", help="等待 running 的最长秒数（默认 600）")
    sp.set_defaults(func=cmd_compute_connect)

    sp = sub.add_parser(
        "upload",
        aliases=["up"],
        parents=[parent_parser()],
        help="上传本地文件/目录到实例（scp）",
        description="scp -r 上传：最后一个参数是远端目标路径，前面是本地路径。",
    )
    sp.add_argument("id", help="实例 ID")
    sp.add_argument("paths", nargs="+", metavar="LOCAL... REMOTE", help="本地路径... 远端目标路径")
    sp.set_defaults(func=cmd_compute_upload)

    sp = sub.add_parser(
        "download",
        aliases=["down"],
        parents=[parent_parser()],
        help="下载实例上的文件/目录到本地（scp）",
        description="scp -r 下载：最后一个参数是本地目标路径，前面是远端路径。",
    )
    sp.add_argument("id", help="实例 ID")
    sp.add_argument("paths", nargs="+", metavar="REMOTE... LOCAL", help="远端路径... 本地目标路径")
    sp.set_defaults(func=cmd_compute_download)

    sp = sub.add_parser(
        "jupyter",
        parents=[parent_parser()],
        help="获取实例的 Jupyter Token",
        description="GET /compute/instances/jupyter-token。",
    )
    sp.add_argument("ids", nargs="+", help="实例 ID")
    sp.add_argument("--json", action="store_true", help="输出原始 JSON")
    sp.set_defaults(func=cmd_compute_jupyter)

    pp = sub.add_parser(
        "ports",
        help="管理实例公网 HTTP 端口映射",
        description="为实例添加/删除公网 HTTP 端口映射（容器端口范围 1024-29999）。",
    )
    psub = pp.add_subparsers(dest="ports_command", metavar="<add|rm>")

    psp = psub.add_parser(
        "add",
        parents=[parent_parser()],
        help="添加公网 HTTP 端口映射",
        description="POST /compute/instances/ports。",
    )
    psp.add_argument("ids", help="实例 ID（多个用逗号分隔）")
    psp.add_argument("ports", nargs="+", help="容器端口号（1024-29999），可多个")
    psp.add_argument("--json", action="store_true", help="输出原始 JSON")
    psp.set_defaults(func=cmd_compute_ports_add)

    psp = psub.add_parser(
        "rm",
        aliases=["remove", "del"],
        parents=[parent_parser()],
        help="删除公网端口映射",
        description="DELETE /compute/instances/ports。",
    )
    psp.add_argument("ids", help="实例 ID（多个用逗号分隔）")
    psp.add_argument("ports", nargs="+", help="容器端口号，可多个")
    psp.add_argument("--json", action="store_true", help="输出原始 JSON")
    psp.set_defaults(func=cmd_compute_ports_rm)
    pp.set_defaults(_parser=pp)

    p.set_defaults(_parser=p)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _parse_ids(values) -> list:
    ids = []
    if isinstance(values, str):
        values = [values]
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in ids:
                ids.append(part)
    if not ids:
        raise CliError("缺少实例 ID")
    return ids


def _fmt_ts(value) -> str:
    if not isinstance(value, (int, float)) or not value:
        return "-"
    try:
        return datetime.fromtimestamp(float(value) / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return str(value)


def _fmt_rate(value) -> str:
    if not isinstance(value, (int, float)):
        return "-"
    try:
        if value <= 1:
            return f"{value * 100:.1f}%"
        return f"{value:.1f}%"
    except (TypeError, ValueError):
        return str(value)


def _fmt_price(value) -> str:
    if isinstance(value, (int, float)):
        return f"{value:.2f}"
    return "-" if value is None else str(value)


def _validate_password(password: str) -> str:
    if len(password) < 12:
        raise CliError("SSH 密码至少需要 12 位")
    if not re.search(r"[A-Z]", password):
        raise CliError("SSH 密码至少需要包含一个大写字母（A-Z）")
    if not all(33 <= ord(ch) <= 126 for ch in password):
        raise CliError("SSH 密码只能包含数字、大小写字母及英文标点（不能有空格或中文）")
    return password


def _read_password(args, *, confirm: bool = False) -> str:
    if getattr(args, "password", None):
        return args.password
    if not sys.stdin.isatty():
        line = sys.stdin.readline().rstrip("\r\n")
        if line:
            return line
        raise CliError("缺少 SSH 密码：使用 --password 或通过标准输入传入")
    first = getpass.getpass("SSH 密码（至少 12 位且含大写字母）: ")
    if confirm:
        second = getpass.getpass("再次输入密码: ")
        if first != second:
            raise CliError("两次输入的密码不一致")
    return first


def _results_failed(results) -> bool:
    if not isinstance(results, list):
        return False
    return any(not (isinstance(item, dict) and item.get("success")) for item in results)


def _print_action_results(args, results, action: str) -> int:
    if not isinstance(results, list):
        if args.json:
            print_json(results)
            return 0
        raise ApiError("接口返回格式异常：" + json.dumps(results, ensure_ascii=False)[:300])
    if args.json:
        print_json(results)
    else:
        rows = []
        for item in results:
            if not isinstance(item, dict):
                continue
            rows.append(
                [
                    item.get("id") or "-",
                    "成功" if item.get("success") else "失败",
                    item.get("error") or "",
                ]
            )
        print_table(["实例 ID", "结果", "错误"], rows, max_col_widths=[30, 8, 50])
    if _results_failed(results):
        failed = sum(
            1 for item in results if not (isinstance(item, dict) and item.get("success"))
        )
        print(f"moark: {action}失败：{failed}/{len(results)} 个实例", file=sys.stderr)
        return 1
    return 0


def _ssh_command(instance):
    """从 ssh_props 或实例字段解析 ssh 命令；未知结构返回 None。"""
    if not isinstance(instance, dict):
        return None
    props = instance.get("ssh_props")
    sources = []
    if isinstance(props, dict):
        sources.append(props)
    sources.append(instance)
    for source in sources:
        for key in ("command", "ssh_command", "ssh_cmd", "cmd"):
            value = source.get(key)
            if isinstance(value, str) and "ssh" in value.lower():
                return value.strip()
        nested = source.get("ssh")
        if isinstance(nested, dict):
            found = _ssh_command({"ssh_props": nested})
            if found:
                return found
    props = props if isinstance(props, dict) else {}

    def pick(*keys):
        for source in (props, instance):
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    user = pick("username", "user", "user_name", "login", "ssh_user", "ssh_username")
    host = pick("host", "hostname", "ip", "host_ip", "address", "ip_address", "ssh_host")
    port = pick("port", "ssh_port")
    if user and host:
        command = f"ssh {user}@{host}"
        if port not in (None, ""):
            command += f" -p {port}"
        return command
    return None


def _ssh_target(instance):
    """解析 SSH 连接目标（user/host/port）；字段缺失返回 None。"""
    if not isinstance(instance, dict):
        return None
    props = instance.get("ssh_props") if isinstance(instance.get("ssh_props"), dict) else {}

    def pick(*keys):
        for source in (props, instance):
            for key in keys:
                value = source.get(key)
                if value not in (None, ""):
                    return value
        return None

    user = pick("ssh_user", "ssh_username", "username", "user", "user_name", "login")
    host = pick("ssh_host", "host", "hostname", "ip", "host_ip", "address", "ip_address")
    port = pick("ssh_port", "port")
    if not user or not host:
        return None
    try:
        port_number = int(port) if port not in (None, "") else 22
    except (TypeError, ValueError):
        port_number = 22
    return {"user": str(user), "host": str(host), "port": port_number}


@contextlib.contextmanager
def _ssh_env(password):
    """构造子进程环境；有密码时通过 SSH_ASKPASS 注入，避免出现在命令行参数里。"""
    env = os.environ.copy()
    script_path = None
    try:
        if password:
            fd, script_path = tempfile.mkstemp(prefix="moark-askpass-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write('#!/bin/sh\nprintf "%s\\n" "$MOARK_SSH_PASSWORD"\n')
                os.chmod(script_path, 0o700)
            except Exception:
                try:
                    os.unlink(script_path)
                except OSError:
                    pass
                raise
            env["MOARK_SSH_PASSWORD"] = password
            env["SSH_ASKPASS"] = script_path
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = env.get("DISPLAY") or "moark:0"
        yield env
    finally:
        if script_path:
            try:
                os.unlink(script_path)
            except OSError:
                pass


def _ssh_password_for(args, instance_id, *, prompt_save=True):
    pw = get_ssh_password(instance_id)
    if pw:
        return pw
    if prompt_save and sys.stdin.isatty():
        pw = getpass.getpass(f"实例 {instance_id} 的 SSH 密码（将保存到本机凭据）：")
        pw = (pw or "").strip()
        if not pw:
            raise CliError("SSH 密码为空")
        save_ssh_password(instance_id, pw)
        print(
            paint("已保存该实例的 SSH 密码到本机凭据，后续无需重复输入", "dim", stream=sys.stderr),
            file=sys.stderr,
        )
        return pw
    raise CliError(
        f"未找到实例 {instance_id} 的 SSH 密码：请先运行 `moark compute passwd {instance_id}`（设置并保存）"
        f"或 `moark compute save-passwd {instance_id}`（保存已有密码），或设置环境变量 MOARK_SSH_PASSWORD"
    )


def _get_single_instance(client: Client, instance_id: str, *, timeout=None):
    instances = _get_instances(client, [instance_id], timeout=timeout)
    inst = next((item for item in instances if item.get("id") == instance_id), None)
    if not inst:
        raise CliError(f"未找到实例 {instance_id}")
    return inst


def _ensure_running(
    client: Client,
    instance_id: str,
    *,
    start: bool,
    no_gpu: bool,
    interval: float,
    wait_timeout: float,
):
    instance = _get_single_instance(client, instance_id)
    status = instance.get("status")
    if status == "running":
        return instance
    if start and status == "stopped":
        query = {"ids": instance_id}
        if no_gpu:
            query["with_gpu"] = "false"
        results = client.request("POST", "/compute/instances/start", query=query).json()
        if not isinstance(results, list):
            raise CliError("开机返回格式异常：" + json.dumps(results, ensure_ascii=False)[:200])
        if _results_failed(results):
            detail = "; ".join(
                str(item.get("error"))
                for item in results
                if isinstance(item, dict) and item.get("error")
            )
            raise CliError(f"开机失败：{detail or '接口返回失败'}")
        print(
            paint(
                f"已发起{'无卡' if no_gpu else ''}开机：{instance_id}，等待进入 running…",
                "dim",
                stream=sys.stderr,
            ),
            file=sys.stderr,
            flush=True,
        )
    elif status in ("pending", "restarting"):
        pass
    else:
        hint = "本命令加 --start 可自动开机" if not start else f"请先运行 `moark compute start {instance_id}`"
        raise CliError(f"实例 {instance_id} 当前状态为 {status or '未知'}，无法 SSH；{hint}")
    instances, states = _wait_instances(
        client, [instance_id], interval=max(float(interval), 0.05), timeout=wait_timeout
    )
    state = states[0] if states else "unknown"
    if state != "running":
        raise CliError(f"实例 {instance_id} 未进入 running 状态（当前：{state}）")
    final = next((item for item in instances if item.get("id") == instance_id), None)
    return final or _get_single_instance(client, instance_id)


def _finish_stop(client: Client, instance_id: str, exit_code: int) -> int:
    try:
        results = client.request(
            "POST", "/compute/instances/shutdown", query={"ids": instance_id}
        ).json()
        if not isinstance(results, list):
            raise ApiError("关机返回格式异常：" + json.dumps(results, ensure_ascii=False)[:200])
        if _results_failed(results):
            detail = "; ".join(
                str(item.get("error"))
                for item in results
                if isinstance(item, dict) and item.get("error")
            )
            raise CliError(f"关机失败：{detail or '接口返回失败'}")
        print(
            paint(f"已关机实例 {instance_id}（停止计费；数据保留 36 小时）", "dim", stream=sys.stderr),
            file=sys.stderr,
            flush=True,
        )
        return exit_code
    except (CliError, ApiError) as exc:
        print(
            f"moark: 警告：自动关机失败：{exc}；请立即手动运行 `moark compute stop {instance_id}` 避免继续计费",
            file=sys.stderr,
        )
        return exit_code if exit_code != 0 else 1


def _run_local_command(cmd, env=None) -> int:
    try:
        code = subprocess.call(cmd, env=env)
    except FileNotFoundError:
        raise CliError(f"未找到 {cmd[0]} 命令，请确认本机已安装 OpenSSH 客户端") from None
    except KeyboardInterrupt:
        raise
    return code if code >= 0 else 128 + abs(code)


def _get_instances(client: Client, ids, *, timeout=None):
    data = client.request(
        "GET", "/compute/instances", query={"ids": ",".join(ids)}, timeout=timeout
    ).json()
    if not isinstance(data, list):
        raise ApiError("实例列表返回格式异常：" + json.dumps(data, ensure_ascii=False)[:300])
    return [item for item in data if isinstance(item, dict)]


def _wait_instances(client: Client, ids, *, interval: float = 5.0, timeout: float = 600.0, stream=None):
    stream = sys.stderr if stream is None else stream
    start = time.monotonic()
    last = {}
    while True:
        elapsed = time.monotonic() - start
        remaining = timeout - elapsed
        if remaining <= 0:
            raise CliError(
                f"等待实例超时（{elapsed:.0f}s）：{', '.join(ids)}；"
                f"可用 `moark compute list --ids {','.join(ids)}` 查看状态"
            )
        request_timeout = max(0.05, remaining)
        if getattr(client, "timeout", None):
            request_timeout = min(request_timeout, float(client.timeout))
        try:
            instances = _get_instances(client, ids, timeout=request_timeout)
        except ApiError:
            if time.monotonic() - start >= timeout:
                raise CliError(
                    f"等待实例超时（{time.monotonic() - start:.0f}s）：{', '.join(ids)}"
                ) from None
            raise
        by_id = {item.get("id"): item for item in instances}
        states = []
        for iid in ids:
            state = (by_id.get(iid) or {}).get("status", "unknown")
            states.append(state)
            if last.get(iid) != state:
                print(
                    paint(f"[{elapsed:4.0f}s] 实例 {iid}: {state}", "dim", stream=stream),
                    file=stream,
                    flush=True,
                )
                last[iid] = state
        if all(state in ("running", "failed", "stopped") for state in states):
            return instances, states
        elapsed = time.monotonic() - start
        remaining = timeout - elapsed
        if remaining <= 0:
            raise CliError(
                f"等待实例超时（{elapsed:.0f}s）：{', '.join(ids)}；"
                f"可用 `moark compute list --ids {','.join(ids)}` 查看状态"
            )
        time.sleep(min(max(float(interval), 0.05), remaining))


# ---------------------------------------------------------------------------
# 命令实现
# ---------------------------------------------------------------------------


def cmd_compute_specs(args):
    client = make_client(args, require_auth=True)
    query = {"zone": args.zone} if args.zone else None
    data = client.request("GET", "/compute/specs", query=query).json()
    if args.json:
        print_json(data)
        return 0
    specs = data if isinstance(data, list) else []
    if not specs:
        print("暂无算力型号")
        return 0
    rows = []
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        kind = "CPU" if spec.get("cpu_model") else ("虚拟GPU" if spec.get("is_virtual_gpu") else "GPU")
        rows.append(
            [
                spec.get("zone") or "-",
                spec.get("gpu_model_id") if spec.get("gpu_model_id") is not None else "-",
                spec.get("gpu_model") or "-",
                kind,
                spec.get("gpu_vram") if spec.get("gpu_vram") is not None else "-",
                spec.get("max_gpu_per_node") if spec.get("max_gpu_per_node") is not None else "-",
                _fmt_price(spec.get("hour_price")),
                _fmt_price(spec.get("cpu_hour_price")),
            ]
        )
    print_table(
        ["专区", "型号 ID", "型号", "类型", "显存/GB", "单节点上限", "¥/小时", "无卡¥/小时"],
        rows,
        max_col_widths=[10, 8, 24, 8, 8, 10, 10, 11],
    )
    return 0


def _product_rentable(item) -> bool:
    try:
        return int(item.get("health_status") or 0) == 1 and int(item.get("gpu_idle") or 0) > 0
    except (TypeError, ValueError):
        return False


def _fetch_market_products(client: Client):
    base = os.environ.get("MOARK_MARKET_BASE_URL", "https://moark.com").rstrip("/")
    url = f"{base}/api/base/market/products"
    items = []
    page = 1
    while True:
        data = client.request("GET", url, query={"page": page, "size": 100}).json()
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ApiError("算力市场接口返回格式异常：" + json.dumps(data, ensure_ascii=False)[:300])
        batch = data["items"]
        items.extend(item for item in batch if isinstance(item, dict))
        try:
            total = int(data.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        if not batch or len(items) >= total or page >= 20:
            return items
        page += 1


def cmd_compute_stock(args):
    client = make_client(args)
    items = _fetch_market_products(client)
    if args.model:
        needle = args.model.lower()
        items = [
            item
            for item in items
            if needle in str(item.get("gpu_model") or "").lower()
            or needle in str(item.get("ident") or "").lower()
        ]
    if args.available:
        items = [item for item in items if _product_rentable(item)]
    if args.json:
        print_json(items)
        return 0
    if not items:
        print("没有匹配的算力产品")
        return 0
    if args.nodes:
        rows = []
        for item in sorted(
            items,
            key=lambda x: (not _product_rentable(x), str(x.get("gpu_model") or ""), str(x.get("ident") or "")),
        ):
            rentable = _product_rentable(item)
            if rentable:
                state = "可租"
            elif int(item.get("health_status") or 0) != 1:
                state = "维护中"
            else:
                state = "售罄"
            vram = "CPU" if item.get("cpu_product") else (item.get("vram") if item.get("vram") is not None else "-")
            rows.append(
                [
                    state,
                    item.get("ident") or "-",
                    item.get("gpu_model") or "-",
                    str(vram),
                    item.get("region") or item.get("vendor") or "-",
                    f"{int(item.get('gpu_idle') or 0)}/{int(item.get('gpu_num') or 0)}",
                    _fmt_price(item.get("hour_price")),
                ]
            )
        print_table(
            ["状态", "节点", "型号", "显存/GB", "专区", "可租/总数", "¥/小时"],
            rows,
            max_col_widths=[6, 34, 24, 8, 24, 9, 8],
        )
        return 0
    groups = {}
    for item in items:
        vram = "CPU" if item.get("cpu_product") else str(item.get("vram") if item.get("vram") is not None else "-")
        key = (str(item.get("gpu_model") or "-"), vram)
        group = groups.setdefault(
            key, {"idle": 0, "total": 0, "rent_nodes": 0, "nodes": 0, "prices": set()}
        )
        rentable = _product_rentable(item)
        group["idle"] += int(item.get("gpu_idle") or 0) if rentable else 0
        group["total"] += int(item.get("gpu_num") or 0)
        group["nodes"] += 1
        if rentable:
            group["rent_nodes"] += 1
        price = item.get("hour_price")
        if price:
            group["prices"].add(_fmt_price(price))
    rows = []
    for (model, vram), group in groups.items():
        rows.append(
            (
                group["idle"] == 0,
                model,
                [
                    model,
                    vram,
                    f"{group['idle']}/{group['total']}",
                    str(group["rent_nodes"]),
                    str(group["nodes"]),
                    "/".join(sorted(group["prices"])) or "-",
                    "可租" if group["idle"] > 0 else "售罄",
                ],
            )
        )
    rows.sort(key=lambda row: (row[0], row[1]))
    print_table(
        ["型号", "显存/GB", "可租/总数", "有货节点", "节点总数", "¥/小时", "状态"],
        [row[2] for row in rows],
        max_col_widths=[24, 8, 10, 8, 8, 14, 6],
    )
    return 0


def cmd_compute_images(args):
    client = make_client(args, require_auth=True)
    query = {}
    if args.zone:
        query["zone"] = args.zone
    if args.gpu_model_id is not None:
        query["gpu_model_id"] = args.gpu_model_id
    if args.gpu_model:
        query["gpu_model"] = args.gpu_model
    data = client.request("GET", "/compute/images", query=query or None).json()
    if args.json:
        print_json(data)
        return 0
    images = [image for image in (data if isinstance(data, list) else []) if isinstance(image, dict)]
    if not images:
        print("暂无匹配的镜像")
        return 0
    for image in images:
        meta = []
        if image.get("vendor"):
            meta.append(str(image["vendor"]))
        framework = " ".join(
            str(x) for x in (image.get("framework"), image.get("framework_version")) if x
        )
        if framework:
            meta.append(framework)
        language = " ".join(
            str(x) for x in (image.get("language"), image.get("language_version")) if x
        )
        if language:
            meta.append(language)
        driver = " ".join(
            str(x) for x in (image.get("driver"), image.get("driver_version")) if x
        )
        if driver:
            meta.append(driver)
        ident = image.get("ident") or "-"
        print(ident + (f"  ({' · '.join(meta)})" if meta else ""))
    return 0


def cmd_compute_list(args):
    client = make_client(args, require_auth=True)
    query = {"ids": args.ids} if args.ids else None
    data = client.request("GET", "/compute/instances", query=query).json()
    if args.json:
        print_json(data)
        return 0
    instances = [inst for inst in (data if isinstance(data, list) else []) if isinstance(inst, dict)]
    if not instances:
        print("暂无算力实例")
        return 0
    has_zone = any(inst.get("zone") for inst in instances)
    headers = ["实例 ID", "状态"] + (["专区"] if has_zone else []) + ["型号", "数量", "计费", "系统盘", "数据盘", "创建时间"]
    widths = [28, 8] + ([8] if has_zone else []) + [22, 5, 7, 8, 8, 17]
    rows = []
    for inst in instances:
        row = [
            inst.get("id") or "-",
            STATUS_NAMES.get(inst.get("status"), inst.get("status") or "-"),
        ]
        if has_zone:
            row.append(inst.get("zone") or "-")
        row += [
            inst.get("gpu_model") or "-",
            inst.get("gpu_num") if inst.get("gpu_num") is not None else "-",
            BILLING_NAMES.get(inst.get("billing_type"), inst.get("billing_type") or "-"),
            _fmt_rate(inst.get("system_disk_rate")),
            _fmt_rate(inst.get("data_disk_rate")),
            _fmt_ts(inst.get("created_at")),
        ]
        rows.append(row)
    print_table(headers, rows, max_col_widths=widths)
    return 0


def cmd_compute_show(args):
    client = make_client(args, require_auth=True)
    ids = _parse_ids(args.ids)
    instances = _get_instances(client, ids)
    if len(instances) == 1:
        print_json(instances[0])
    else:
        print_json(instances)
    return 0


def cmd_compute_ssh(args):
    client = make_client(args, require_auth=True)
    instances = _get_instances(client, [args.instance_id])
    inst = next((item for item in instances if item.get("id") == args.instance_id), None)
    if not inst:
        raise CliError(f"未找到实例 {args.instance_id}")
    if args.json:
        print_json(inst.get("ssh_props") if inst.get("ssh_props") is not None else inst)
        return 0
    command = _ssh_command(inst)
    if not command:
        raise CliError(
            f"实例 {args.instance_id} 暂未提供 SSH 连接信息（状态：{inst.get('status') or '未知'}）；"
            f"可用 `moark compute show {args.instance_id}` 查看原始数据"
        )
    print(command)
    if inst.get("status") != "running":
        print(
            paint(
                f"注意：实例当前状态为 {inst.get('status') or '未知'}，等待 running 后再连接",
                "yellow",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    return 0


def cmd_compute_create(args):
    if not args.spec_id and not args.gpu_model:
        raise CliError("缺少算力型号：使用 --spec-id <ID> 或 --gpu-model <名称>（`moark compute specs` 查看）")
    if args.count is not None and args.count < 1:
        raise CliError("--count 必须大于 0")
    if args.gpu_num is not None and args.gpu_num < 1:
        raise CliError("--gpu-num 必须大于 0")
    if args.gpu_vram is not None and args.gpu_vram < 0:
        raise CliError("--gpu-vram 不能为负数")
    if args.json and args.wait:
        raise CliError("--json 与 --wait 不能同时使用")
    if args.password:
        _validate_password(args.password)
    body = {"zone": args.zone, "image_ident": args.image}
    if args.spec_id is not None:
        body["gpu_model_id"] = args.spec_id
    if args.gpu_model:
        body["gpu_model"] = args.gpu_model
    if args.gpu_num is not None:
        body["gpu_num"] = args.gpu_num
    if args.gpu_vram is not None:
        body["gpu_vram"] = args.gpu_vram
    if args.count is not None:
        body["instance_count"] = args.count
    if args.same_host:
        body["require_same_host"] = True
    if args.password:
        body["password"] = args.password
    body.update(parse_params(args.param))
    body["zone"] = args.zone
    body["image_ident"] = args.image
    client = make_client(args, require_auth=True)
    response = client.request("POST", "/compute/instances", json_body=body).json()
    if not isinstance(response, list):
        if args.json:
            print_json(response)
            return 0
        raise ApiError("接口返回格式异常：" + json.dumps(response, ensure_ascii=False)[:300])
    created_ids = [
        item.get("id")
        for item in response
        if isinstance(item, dict) and item.get("success") and item.get("id")
    ]
    failed = _results_failed(response)
    if created_ids and args.password:
        for instance_id in created_ids:
            save_ssh_password(instance_id, args.password)
    if args.json:
        print_json(response)
        return 1 if failed else 0
    rows = [
        [
            item.get("id") or "-",
            "成功" if item.get("success") else "失败",
            item.get("error") or "",
        ]
        for item in response
        if isinstance(item, dict)
    ]
    print_table(["实例 ID", "结果", "错误"], rows, max_col_widths=[30, 8, 50])
    if failed:
        print("moark: 创建失败：部分实例未创建成功", file=sys.stderr)
        return 1
    if not created_ids:
        return 0
    if not args.wait:
        if not args.password:
            print(
                paint(
                    "提示：首次 SSH 连接前请设置密码：moark compute passwd <实例ID>；"
                    "连接方式：moark compute ssh <实例ID>",
                    "dim",
                    stream=sys.stderr,
                ),
                file=sys.stderr,
            )
        else:
            print(
                paint(
                    "提示：实例处于 pending，等待 running 后可用 `moark compute ssh <实例ID>` 获取连接命令",
                    "dim",
                    stream=sys.stderr,
                ),
                file=sys.stderr,
            )
        return 0

    instances, states = _wait_instances(
        client, created_ids, interval=args.interval, timeout=args.wait_timeout
    )
    by_id = {item.get("id"): item for item in instances}
    if any(state != "running" for state in states):
        bad = [f"{iid}={state}" for iid, state in zip(created_ids, states) if state != "running"]
        raise CliError(
            "部分实例未进入 running 状态："
            + ", ".join(bad)
            + f"；可用 `moark compute list --ids {','.join(created_ids)}` 查看"
        )
    printed_ssh = False
    for iid in created_ids:
        command = _ssh_command(by_id.get(iid) or {})
        if command:
            print(command)
            printed_ssh = True
    if not printed_ssh:
        print(
            paint("实例已运行；`moark compute ssh <实例ID>` 获取连接命令", "dim", stream=sys.stderr),
            file=sys.stderr,
        )
    return 0


def _run_instance_action(args, path: str, action: str, *, query_extra=None):
    client = make_client(args, require_auth=True)
    ids = _parse_ids(args.ids)
    query = {"ids": ",".join(ids)}
    if query_extra:
        query.update(query_extra)
    results = client.request("POST", path, query=query).json()
    return _print_action_results(args, results, action)


def cmd_compute_start(args):
    extra = {"with_gpu": "false"} if args.no_gpu else None
    return _run_instance_action(args, "/compute/instances/start", "开机", query_extra=extra)


def cmd_compute_stop(args):
    return _run_instance_action(args, "/compute/instances/shutdown", "关机")


def cmd_compute_reboot(args):
    return _run_instance_action(args, "/compute/instances/reboot", "重启")


def cmd_compute_delete(args):
    ids = _parse_ids(args.ids)
    if not args.yes:
        if not sys.stdin.isatty():
            raise CliError(
                "销毁实例不可恢复（将永久删除实例及全部数据）：请加 -y/--yes 确认"
            )
        answer = input(
            f"确认销毁实例 {', '.join(ids)}？此操作不可恢复且会清除全部数据 [y/N] "
        )
        if answer.strip().lower() not in ("y", "yes"):
            print("已取消")
            return 1
    return _run_instance_action(args, "/compute/instances/delete", "销毁")


def cmd_compute_passwd(args):
    if getattr(args, "json", False) and getattr(args, "reboot", False):
        raise CliError("--json 与 --reboot 不能同时使用")
    ids = _parse_ids(args.ids)
    password = _validate_password(_read_password(args, confirm=True))
    client = make_client(args, require_auth=True)
    results = client.request(
        "POST",
        "/compute/instances/change-pass",
        json_body={"ids": ",".join(ids), "password": password},
    ).json()
    code = _print_action_results(args, results, "修改密码")
    changed = code == 0 and isinstance(results, list) and not _results_failed(results)
    if changed and not getattr(args, "no_save", False):
        for instance_id in ids:
            save_ssh_password(instance_id, password)
        print(
            f"已保存 SSH 密码到本机凭据（{ssh_password_path()}，权限 600）；"
            "可直接使用 compute exec / connect / upload / download",
            file=sys.stderr,
        )
    if changed and getattr(args, "reboot", False):
        reboot_results = client.request(
            "POST", "/compute/instances/reboot", query={"ids": ",".join(ids)}
        ).json()
        reboot_code = _print_action_results(args, reboot_results, "重启")
        if reboot_code != 0:
            return reboot_code
        print(
            paint("已重启实例，等待进入 running…", "dim", stream=sys.stderr),
            file=sys.stderr,
            flush=True,
        )
        instances, states = _wait_instances(
            client, ids, interval=max(float(args.interval), 0.05), timeout=args.wait_timeout
        )
        not_running = [f"{iid}={state}" for iid, state in zip(ids, states) if state != "running"]
        if not_running:
            raise CliError("重启后部分实例未进入 running：" + ", ".join(not_running))
        print(paint("实例已重启，新 SSH 密码已生效", "dim", stream=sys.stderr), file=sys.stderr)
    elif changed:
        print(
            paint(
                "提示：修改 SSH 密码后需重启实例生效：moark compute reboot <实例ID>（或下次使用 passwd --reboot）",
                "dim",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    return code


def cmd_compute_save_passwd(args):
    instance_id = args.id.strip()
    if not instance_id:
        raise CliError("缺少实例 ID")
    password = args.password
    if not password:
        if not sys.stdin.isatty():
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("SSH 密码: ")
    password = (password or "").strip()
    if not password:
        raise CliError("缺少 SSH 密码：使用 --password 或通过标准输入传入")
    path = save_ssh_password(instance_id, password)
    print(f"已保存实例 {instance_id} 的 SSH 密码到 {path}（权限 600）")
    return 0


_EXEC_VALUE_OPTIONS = {"--api-key", "--base-url", "--timeout", "--interval", "--wait-timeout"}
_EXEC_FLAG_OPTIONS = {"--no-color", "--start", "--no-gpu", "--stop", "-h", "--help"}
_TOP_VALUE_OPTIONS = {"--api-key", "--base-url", "--timeout"}


def split_exec_argv(argv):
    """把 `compute exec|run` 的远端命令从参数中拆出来（兼容 Python 3.9 的 argparse 限制）。

    返回 (head, remote)：head 交给 argparse；remote 为 None 表示不是 exec 命令，
    为列表（可能为空）表示拆分出的远端命令参数。
    """
    argv = list(argv)
    n = len(argv)
    i = 0
    while i < n:
        tok = argv[i]
        if tok == "--":
            i += 1
            break
        if tok.startswith("--"):
            name = tok.split("=", 1)[0]
            if "=" not in tok and name in _TOP_VALUE_OPTIONS:
                i += 2
            else:
                i += 1
            continue
        if tok.startswith("-") and tok != "-":
            i += 1
            continue
        break
    if i >= n or argv[i] != "compute":
        return argv, None
    i += 1
    if i >= n or argv[i] not in ("exec", "run"):
        return argv, None
    i += 1

    head = argv[:i]
    remote = None
    seen_id = False
    while i < n:
        tok = argv[i]
        if tok == "--":
            remote = argv[i + 1 :]
            break
        if tok.startswith("--") and len(tok) > 2:
            name = tok.split("=", 1)[0]
            if name in _EXEC_FLAG_OPTIONS:
                head.append(tok)
                i += 1
                continue
            if name in _EXEC_VALUE_OPTIONS:
                head.append(tok)
                if "=" not in tok and i + 1 < n:
                    head.append(argv[i + 1])
                    i += 2
                else:
                    i += 1
                continue
        if not seen_id:
            head.append(tok)
            seen_id = True
            i += 1
            continue
        remote = argv[i:]
        break
    return head, (remote if remote is not None else [])


def cmd_compute_exec(args):
    instance_id = args.id.strip()
    command = list(getattr(args, "cmd", None) or [])
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise CliError("缺少要执行的命令：moark compute exec <实例ID> [--start] [--stop] -- <命令...>")
    client = make_client(args, require_auth=True)
    instance = _ensure_running(
        client,
        instance_id,
        start=args.start,
        no_gpu=args.no_gpu,
        interval=args.interval,
        wait_timeout=args.wait_timeout,
    )
    target = _ssh_target(instance)
    if not target:
        raise CliError(
            f"实例 {instance_id} 暂无 SSH 连接信息（状态：{instance.get('status') or '未知'}）；"
            f"可用 `moark compute show {instance_id}` 查看"
        )
    password = _ssh_password_for(args, instance_id)
    if len(command) == 1:
        # 单个参数视为完整命令串（支持 ; | && 等 shell 语法），与 ssh 的语义一致
        remote_command = command[0]
    else:
        remote_command = shlex.join(command)
    ssh_argv = [
        "ssh",
        "-p",
        str(target["port"]),
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
        "-o", "UpdateHostKeys=no",
        f"{target['user']}@{target['host']}",
        remote_command,
    ]
    exit_code = 130
    try:
        with _ssh_env(password) as env:
            exit_code = _run_local_command(ssh_argv, env)
    finally:
        if args.stop:
            exit_code = _finish_stop(client, instance_id, exit_code)
    return exit_code


def cmd_compute_connect(args):
    instance_id = args.id.strip()
    client = make_client(args, require_auth=True)
    instance = _ensure_running(
        client,
        instance_id,
        start=args.start,
        no_gpu=args.no_gpu,
        interval=args.interval,
        wait_timeout=args.wait_timeout,
    )
    target = _ssh_target(instance)
    if not target:
        raise CliError(
            f"实例 {instance_id} 暂无 SSH 连接信息（状态：{instance.get('status') or '未知'}）"
        )
    password = get_ssh_password(instance_id)
    if not password:
        print(
            paint(
                "未找到已保存的 SSH 密码，将由 ssh 提示输入（可先用 `moark compute save-passwd <实例ID>` 保存）",
                "dim",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    ssh_argv = [
        "ssh",
        "-t",
        "-p",
        str(target["port"]),
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
        "-o", "UpdateHostKeys=no",
        f"{target['user']}@{target['host']}",
    ]
    exit_code = 130
    try:
        with _ssh_env(password) as env:
            exit_code = _run_local_command(ssh_argv, env)
    finally:
        if args.stop:
            exit_code = _finish_stop(client, instance_id, exit_code)
    return exit_code


def _running_target(client: Client, instance_id: str):
    instance = _get_single_instance(client, instance_id)
    status = instance.get("status")
    if status != "running":
        raise CliError(
            f"实例 {instance_id} 当前状态为 {status or '未知'}，需先开机：`moark compute start {instance_id}`"
        )
    target = _ssh_target(instance)
    if not target:
        raise CliError(f"实例 {instance_id} 暂无 SSH 连接信息")
    return target


def _scp_argv(target, *, upload: bool, paths):
    base = [
        "scp",
        "-r",
        "-P",
        str(target["port"]),
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=15",
        "-o", "UpdateHostKeys=no",
    ]
    remote_prefix = f"{target['user']}@{target['host']}:"
    if upload:
        local_paths, remote = paths[:-1], paths[-1]
        return base + local_paths + [remote_prefix + remote]
    remote_paths, local = paths[:-1], paths[-1]
    return base + [remote_prefix + remote for remote in remote_paths] + [local]


def cmd_compute_upload(args):
    instance_id = args.id.strip()
    paths = list(args.paths or [])
    if len(paths) < 2:
        raise CliError("用法：moark compute upload <实例ID> <本地路径...> <远端目标路径>")
    for local in paths[:-1]:
        if not os.path.exists(local):
            raise CliError(f"本地路径不存在：{local}")
    client = make_client(args, require_auth=True)
    target = _running_target(client, instance_id)
    password = _ssh_password_for(args, instance_id)
    argv = _scp_argv(target, upload=True, paths=paths)
    with _ssh_env(password) as env:
        return _run_local_command(argv, env)


def cmd_compute_download(args):
    instance_id = args.id.strip()
    paths = list(args.paths or [])
    if len(paths) < 2:
        raise CliError("用法：moark compute download <实例ID> <远端路径...> <本地目标路径>")
    client = make_client(args, require_auth=True)
    target = _running_target(client, instance_id)
    password = _ssh_password_for(args, instance_id)
    argv = _scp_argv(target, upload=False, paths=paths)
    with _ssh_env(password) as env:
        return _run_local_command(argv, env)


def cmd_compute_jupyter(args):
    client = make_client(args, require_auth=True)
    ids = _parse_ids(args.ids)
    results = client.request(
        "GET", "/compute/instances/jupyter-token", query={"ids": ",".join(ids)}
    ).json()
    if not isinstance(results, list):
        if args.json:
            print_json(results)
            return 0
        raise ApiError("接口返回格式异常：" + json.dumps(results, ensure_ascii=False)[:300])
    if args.json:
        print_json(results)
    else:
        rows = [
            [
                item.get("id") or "-",
                "成功" if item.get("success") else "失败",
                item.get("data") or "-",
                item.get("error") or "",
            ]
            for item in results
            if isinstance(item, dict)
        ]
        print_table(
            ["实例 ID", "结果", "Jupyter Token", "错误"],
            rows,
            max_col_widths=[28, 8, 44, 40],
        )
    return 1 if _results_failed(results) else 0


def _parse_ports(values) -> list:
    ports = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if not part:
                continue
            try:
                port = int(part)
            except ValueError:
                raise CliError(f"端口必须是整数：{part!r}") from None
            if not (1024 <= port <= 29999):
                raise CliError(f"端口 {port} 超出范围：容器端口必须在 1024-29999 之间")
            if port not in ports:
                ports.append(port)
    if not ports:
        raise CliError("缺少端口号")
    return ports


def cmd_compute_ports_add(args):
    ids = _parse_ids(args.ids)
    ports = _parse_ports(args.ports)
    client = make_client(args, require_auth=True)
    body = {
        "ids": ",".join(ids),
        "ports": [{"protocol": "HTTP", "port": port} for port in ports],
    }
    results = client.request("POST", "/compute/instances/ports", json_body=body).json()
    if not isinstance(results, list):
        if args.json:
            print_json(results)
            return 0
        raise ApiError("接口返回格式异常：" + json.dumps(results, ensure_ascii=False)[:300])
    if args.json:
        print_json(results)
    else:
        rows = []
        for item in results:
            if not isinstance(item, dict):
                continue
            if item.get("success"):
                mapped = item.get("ports") or []
                if mapped:
                    for entry in mapped:
                        rows.append(
                            [
                                item.get("id") or "-",
                                str(entry.get("port", "")),
                                entry.get("url") or "-",
                                "成功",
                            ]
                        )
                else:
                    rows.append([item.get("id") or "-", "-", "-", "成功"])
            else:
                rows.append(
                    [
                        item.get("id") or "-",
                        "-",
                        item.get("error") or "-",
                        "失败",
                    ]
                )
        print_table(
            ["实例 ID", "容器端口", "公网地址", "结果"],
            rows,
            max_col_widths=[28, 10, 64, 8],
        )
    if _results_failed(results):
        print("moark: 添加端口失败", file=sys.stderr)
        return 1
    return 0


def cmd_compute_ports_rm(args):
    ids = _parse_ids(args.ids)
    ports = _parse_ports(args.ports)
    client = make_client(args, require_auth=True)
    body = {"ids": ",".join(ids), "ports": ports}
    results = client.request("DELETE", "/compute/instances/ports", json_body=body).json()
    return _print_action_results(args, results, "删除端口")
