"""异步任务：状态轮询与结果获取。"""
from __future__ import annotations

import json
import sys
import time

from .client import ApiError, Client
from .errors import CliError
from .ui import paint

TERMINAL_STATUSES = {"success", "failure", "cancelled"}


class TaskTimeout(CliError):
    def __init__(self, task_id: str, elapsed: float):
        super().__init__(
            f"等待任务 {task_id} 超时（{elapsed:.0f}s）；可用 `moark task wait {task_id}` 继续等待"
        )
        self.task_id = task_id


def get_task_status(client: Client, task_id: str, *, timeout=None) -> str:
    data = client.request("GET", f"/task/{task_id}/status", timeout=timeout).json()
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in ("status", "data", "result"):
            value = data.get(key)
            if isinstance(value, str):
                return value
    return str(data)


def wait_task(
    client: Client,
    task_id: str,
    *,
    interval: float = 5.0,
    timeout: float = 1800.0,
    stream=None,
):
    stream = sys.stderr if stream is None else stream
    interval = max(0.0, float(interval))
    timeout = max(0.0, float(timeout))
    start = time.monotonic()
    last = None
    while True:
        elapsed = time.monotonic() - start
        remaining = timeout - elapsed
        if remaining <= 0:
            raise TaskTimeout(task_id, elapsed)
        request_timeout = max(0.05, remaining)
        if getattr(client, "timeout", None):
            request_timeout = min(request_timeout, float(client.timeout))
        try:
            status = get_task_status(client, task_id, timeout=request_timeout)
        except ApiError:
            elapsed = time.monotonic() - start
            if elapsed >= timeout:
                raise TaskTimeout(task_id, elapsed) from None
            raise
        elapsed = time.monotonic() - start
        if status != last:
            print(
                paint(f"[{elapsed:4.0f}s] 任务 {task_id}: {status}", "dim", stream=stream),
                file=stream,
                flush=True,
            )
            last = status
        if status in TERMINAL_STATUSES:
            return status
        elapsed = time.monotonic() - start
        remaining = timeout - elapsed
        if remaining <= 0:
            raise TaskTimeout(task_id, elapsed)
        time.sleep(min(max(interval, 0.05), remaining))


def get_task_record(client: Client, task_id: str):
    return client.request("GET", f"/task/{task_id}").json()


def get_task_output(client: Client, task_id: str):
    return client.request("GET", f"/task/{task_id}/get").json()


def failure_detail(client: Client, task_id: str) -> str:
    try:
        record = get_task_record(client, task_id)
    except CliError:
        return "任务执行失败（可用 `moark task show 查看详情`）"
    if isinstance(record, dict):
        for key in ("error", "error_msg", "message", "fail_reason"):
            value = record.get(key)
            if value:
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        output = record.get("output")
        if output:
            return output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    return "任务执行失败"
