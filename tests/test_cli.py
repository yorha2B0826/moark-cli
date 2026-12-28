"""moark CLI 单元测试：使用本地 mock HTTP 服务驱动真实子进程。"""
from __future__ import annotations

import base64
import http.server
import json
import os
import shutil
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
PYTHON = sys.executable

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
TINY_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
TINY_MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 32

MODELS = [
    {
        "id": "chat-model",
        "object": "model",
        "owned_by": "acme",
        "description": "A chat model for tests",
        "operations": [
            {
                "type": "text2text",
                "name": "文本对话",
                "path": "v1/chat/completions",
                "price": "0.0000",
                "input_million_tokens_price": "2.00000000",
                "output_million_tokens_price": "8.00000000",
                "unit_tag": {"slug": "token", "name": "百万 Token"},
            }
        ],
    },
    {
        "id": "image-model",
        "object": "model",
        "owned_by": "acme",
        "description": "An image model for tests",
        "operations": [
            {"type": "text2image", "name": "文生图", "path": "v1/images/generations", "price": "0.0050"}
        ],
    },
    {
        "id": "video-model",
        "object": "model",
        "owned_by": "other-vendor",
        "description": "A video model for tests",
        "operations": [
            {"type": "text2video", "name": "视频生成", "path": "v1/async/videos/generations"}
        ],
    },
]


class MockState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.requests = []
        self.polls = {}
        self.compute_polls = {}
        self.instances = [
            {
                "id": "inst-1",
                "gpu_model": "H800",
                "zone": "gitee",
                "gpu_num": 1,
                "billing_type": "pay_as_you_go",
                "system_disk_rate": 0.23,
                "data_disk_rate": 0.05,
                "ssh_props": {
                    "vm_id": "vm-abc",
                    "ssh_user": "root+vm-abc",
                    "ssh_host": "1.2.3.4",
                    "ssh_port": 2222,
                    "jupyter_host": "1.2.3.4",
                    "jupyter_port": 8888,
                    "jupyter_token": "tok",
                },
                "status": "running",
                "created_at": 1774601072000,
                "updated_at": 1774601072000,
            },
            {
                "id": "inst-2",
                "gpu_model": "CPU",
                "zone": "gitee",
                "gpu_num": 4,
                "billing_type": "daily",
                "system_disk_rate": 0.0,
                "data_disk_rate": 0.0,
                "ssh_props": {},
                "status": "stopped",
                "created_at": 1774601000000,
            },
        ]

    def find(self, path):
        return [r for r in self.requests if r["path"] == path]


class FileServerState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.records = []

    def find(self, path):
        return [r for r in self.records if r["path"] == path]


class MockApp:
    def __init__(self):
        self.state = MockState()
        self.base_url = ""
        self.root_url = ""
        self.files_root = ""
        self.single_task_item = False

    def _json(self, handler, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def _bytes(self, handler, data, content_type, status=200):
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def _redirect(self, handler, location, status=302):
        handler.send_response(status)
        handler.send_header("Location", location)
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    def _error(self, handler, status, message):
        self._json(
            handler,
            {"error": {"code": str(status), "message": message, "type": "server_error"}},
            status,
        )

    def _unauth(self, handler):
        self._json(
            handler,
            {"error": {"code": "401", "message": "Unauthorized", "type": "authentication_error"}},
            401,
        )

    def _auth_ok(self, handler):
        return handler.headers.get("Authorization") == "Bearer test-key"

    def handle(self, handler):
        parsed = urllib.parse.urlparse(handler.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        record = {
            "method": handler.command,
            "path": path,
            "query": {k: v[-1] if len(v) == 1 else v for k, v in query.items()},
            "headers": {k.lower(): v for k, v in handler.headers.items()},
            "body": raw,
        }
        self.state.requests.append(record)
        try:
            self._dispatch(handler, record, path)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _dispatch(self, handler, record, path):
        method = record["method"]
        raw = record["body"]

        if path == "/v1/close":
            handler.close_connection = True
            return
        if path == "/v1/redirect-same":
            return self._redirect(handler, f"{self.root_url}/v1/models")
        if path == "/v1/redirect-cross":
            return self._redirect(handler, f"{self.files_root}/files/echo.json")

        # ---- 算力市场公开库存接口（网页使用，非官方 OpenAPI） ----
        if path == "/api/base/market/products" and method == "GET":
            products = [
                {
                    "ident": "node-c550-a",
                    "gpu_model": "曦云 C550",
                    "gpu_model_id": 25,
                    "vram": 64,
                    "gpu_type": "gpu",
                    "gpu_num": 8,
                    "gpu_idle": 3,
                    "hour_price": 6.0,
                    "health_status": 1,
                    "product_type": "physical_gpu",
                    "cpu_product": False,
                    "cpu_hour_price": 0.5,
                    "region": "gitee-xili",
                    "vendor": "gitee",
                },
                {
                    "ident": "node-c550-b",
                    "gpu_model": "曦云 C550",
                    "gpu_model_id": 25,
                    "vram": 64,
                    "gpu_type": "gpu",
                    "gpu_num": 8,
                    "gpu_idle": 0,
                    "hour_price": 6.0,
                    "health_status": 1,
                    "product_type": "physical_gpu",
                    "cpu_product": False,
                    "cpu_hour_price": 0.5,
                    "region": "gitee-xili",
                    "vendor": "gitee",
                },
                {
                    "ident": "node-5090-a",
                    "gpu_model": "RTX 5090",
                    "gpu_model_id": 5,
                    "vram": 32,
                    "gpu_type": "gpu",
                    "gpu_num": 8,
                    "gpu_idle": 0,
                    "hour_price": 4.0,
                    "health_status": 1,
                    "product_type": "physical_gpu",
                    "cpu_product": False,
                    "cpu_hour_price": 0.5,
                    "region": "gitee-xili",
                    "vendor": "gitee",
                },
                {
                    "ident": "node-910b-a",
                    "gpu_model": "Ascend 910B2",
                    "gpu_model_id": 22,
                    "vram": 64,
                    "gpu_type": "gpu",
                    "gpu_num": 4,
                    "gpu_idle": 2,
                    "hour_price": 4.0,
                    "health_status": 1,
                    "product_type": "physical_gpu",
                    "cpu_product": False,
                    "cpu_hour_price": 0.5,
                    "region": "gitee-dengjia",
                    "vendor": "gitee",
                },
                {
                    "ident": "node-s5000-bad",
                    "gpu_model": "MTT S5000",
                    "gpu_model_id": 17,
                    "vram": 80,
                    "gpu_type": "gpu",
                    "gpu_num": 8,
                    "gpu_idle": 4,
                    "hour_price": 8.0,
                    "health_status": 0,
                    "product_type": "physical_gpu",
                    "cpu_product": False,
                    "cpu_hour_price": 0.5,
                    "region": "moore-vms",
                    "vendor": "moore",
                },
            ]
            return self._json(handler, {"total": len(products), "items": products})

        # ---- 公开模型接口 ----
        if path == "/v1/models" and method == "GET":
            return self._json(handler, {"object": "list", "data": MODELS})
        if path == "/v1/models/capabilities" and method == "GET":
            return self._json(
                handler,
                {
                    "models": [
                        {
                            "slug": "chat-model",
                            "display_name": "Chat Model",
                            "default_reasoning_level": "high",
                            "supported_reasoning_levels": [
                                {"effort": "low", "description": ""},
                                {"effort": "high", "description": ""},
                            ],
                        }
                    ]
                },
            )

        # ---- 算力市场 ----
        if path.startswith("/v1/compute/"):
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._dispatch_compute(handler, record, path)

        # ---- 需要鉴权的接口 ----
        if path == "/v1/tokens/packages/balance" and method == "GET":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._json(
                handler,
                {
                    "total_amount": 100.0,
                    "used_amount": 12.5,
                    "balance": 87.5,
                    "details": [
                        {"name": "全模型资源包", "ident": "pkg-1", "amount": 100.0, "balance": 87.5}
                    ],
                },
            )

        if path == "/v1/chat/completions" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            if body.get("stream"):
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
                handler.send_header("Cache-Control", "no-cache")
                handler.end_headers()
                events = [
                    {"choices": [{"delta": {"reasoning_content": "thinking..."}}]},
                    {"choices": [{"delta": {"content": "Hello"}}]},
                    {"choices": [{"delta": {"content": " world"}}]},
                    {
                        "choices": [{"delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    },
                ]
                for event in events:
                    line = "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                    handler.wfile.write(line.encode("utf-8"))
                    handler.wfile.flush()
                handler.wfile.write(b"data: [DONE]\n\n")
                handler.wfile.flush()
                handler.close_connection = True
                return
            return self._json(
                handler,
                {
                    "id": "chatcmpl-1",
                    "object": "chat.completion",
                    "model": body.get("model"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Hello world"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )

        if path == "/v1/images/generations" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            count = int(body.get("n") or 1)
            if "url" in str(body.get("prompt", "")):
                data = [{"url": f"{self.files_root}/files/img.png"} for _ in range(count)]
            else:
                data = [
                    {"b64_json": base64.b64encode(TINY_PNG).decode("ascii")}
                    for _ in range(count)
                ]
            return self._json(handler, {"created": 1, "data": data})

        if path == "/v1/images/edits" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._json(
                handler,
                {"created": 1, "data": [{"b64_json": base64.b64encode(TINY_PNG).decode("ascii")}]},
            )

        if path == "/v1/audio/speech" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            if body.get("response_data_format") == "url":
                return self._json(
                    handler,
                    {"url": f"{self.files_root}/files/a.mp3", "created": 1, "format": "mp3"},
                )
            return self._bytes(handler, TINY_MP3, "audio/mpeg")

        if path == "/v1/audio/transcriptions" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._json(
                handler,
                {"text": "你好世界", "language": "zh", "segments": []},
            )

        if path == "/v1/async/videos/generations" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            task_id = "t2" if "fail" in str(body.get("prompt", "")) else "t1"
            return self._json(
                handler,
                {
                    "task_id": task_id,
                    "status": "waiting",
                    "output": {},
                    "created_at": "2026-12-28T10:00:00",
                    "urls": {"get": f"{self.root_url}/v1/task/{task_id}", "cancel": ""},
                },
            )

        if path == "/v1/async/videos/image-to-video" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._json(
                handler,
                {"task_id": "t1", "status": "waiting", "output": {}, "created_at": "2026-12-28T10:00:00", "urls": {"get": "", "cancel": ""}},
            )

        # ---- 任务接口 ----
        if path.startswith("/v1/task/"):
            if not self._auth_ok(handler):
                return self._unauth(handler)
            parts = [p for p in path.split("/") if p]
            # parts: v1, task, <id>, [action]
            task_id = parts[2]
            action = parts[3] if len(parts) > 3 else None
            if action == "status" and method == "GET":
                if task_id == "t2":
                    return self._json(handler, "failure")
                if task_id == "slow":
                    time.sleep(2)
                    return self._json(handler, "success")
                count = self.state.polls.get(task_id, 0) + 1
                self.state.polls[task_id] = count
                status = "waiting" if count == 1 else ("in_progress" if count == 2 else "success")
                return self._json(handler, status)
            if action == "get" and method == "GET":
                if task_id == "t1":
                    return self._json(handler, {"video_url": f"{self.files_root}/files/v.mp4"})
                return self._error(handler, 400, "task is not successful")
            if action == "cancel" and method == "POST":
                return self._json(handler, {"task_id": task_id, "status": "cancelled"})
            if action is None and method == "GET":
                if task_id == "t1":
                    return self._json(
                        handler,
                        {
                            "task_id": "t1",
                            "status": "success",
                            "output": {"video_url": f"{self.files_root}/files/v.mp4"},
                        },
                    )
                return self._json(
                    handler,
                    {"task_id": "t2", "status": "failure", "error": "content violation"},
                )

        if path == "/v1/tasks" and method == "GET":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            single = {
                "task_id": "t1",
                "status": "success",
                "created_at": "2026-12-28 10:00:00",
                "price": 1.5,
                "currency": "CNY",
            }
            items = single if self.single_task_item else [
                single,
                {
                    "task_id": "t2",
                    "status": "failure",
                    "created_at": "2026-12-28 09:00:00",
                    "price": 0,
                    "currency": "CNY",
                },
            ]
            return self._json(
                handler,
                {"total": 1 if self.single_task_item else 2, "items": items},
            )

        if path == "/v1/tasks/available-quota" and method == "GET":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            return self._json(handler, {"available": 3, "max_concurrency": 5})

        if path == "/v1/embeddings" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            return self._json(
                handler,
                {
                    "object": "list",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2, 0.3]}],
                    "model": body.get("model"),
                    "usage": {"prompt_tokens": 2, "total_tokens": 2},
                },
            )

        if path == "/v1/rerank" and method == "POST":
            if not self._auth_ok(handler):
                return self._unauth(handler)
            body = json.loads(raw.decode("utf-8") or "{}")
            docs = body.get("documents") or []
            order = [1, 0] if len(docs) > 1 else [0]
            results = [
                {
                    "index": idx,
                    "relevance_score": 0.9 if rank == 0 else 0.2,
                    "document": {"text": docs[idx] if idx < len(docs) else ""},
                }
                for rank, idx in enumerate(order)
            ]
            if body.get("top_n"):
                results = results[: int(body["top_n"])]
            return self._json(handler, {"model": body.get("model"), "results": results})

        return self._error(handler, 404, "not found")

    def _dispatch_compute(self, handler, record, path):
        method = record["method"]
        query = record["query"]
        raw = record["body"]

        if path == "/v1/compute/specs" and method == "GET":
            specs = [
                {"zone": "gitee", "gpu_model": "H800", "gpu_model_id": 7, "max_gpu_per_node": 8, "gpu_vram": 80, "hour_price": 10.5, "is_virtual_gpu": False, "cpu_model": False, "cpu_hour_price": 1.2},
                {"zone": "gitee", "gpu_model": "CPU", "gpu_model_id": 9, "max_gpu_per_node": 64, "gpu_vram": 0, "hour_price": 0, "is_virtual_gpu": False, "cpu_model": True, "cpu_hour_price": 0.5},
                {"zone": "metax", "gpu_model": "MXC500", "gpu_model_id": 11, "max_gpu_per_node": 4, "gpu_vram": 64, "hour_price": 8.0, "is_virtual_gpu": False, "cpu_model": False, "cpu_hour_price": 1.0},
            ]
            if query.get("zone"):
                specs = [s for s in specs if s["zone"] == query["zone"]]
            return self._json(handler, specs)

        if path == "/v1/compute/images" and method == "GET":
            images = [
                {"ident": "pytorch-2.5-cu12", "vendor": "nvidia", "framework": "PyTorch", "framework_version": "2.5", "language": "Python", "language_version": "3.11", "driver": "CUDA", "driver_version": "12.4"},
                {"ident": "vllm-0.6", "vendor": "nvidia", "framework": "vLLM", "framework_version": "0.6", "language": "Python", "language_version": "3.11", "driver": "CUDA", "driver_version": "12.4"},
            ]
            return self._json(handler, images)

        if path == "/v1/compute/instances":
            if method == "GET":
                ids = [x for x in (query.get("ids") or "").split(",") if x]
                out = []
                for inst in self.state.instances:
                    if ids and inst["id"] not in ids:
                        continue
                    if inst["id"].startswith("inst-new-") and inst.get("status") == "pending":
                        count = self.state.compute_polls.get(inst["id"], 0) + 1
                        self.state.compute_polls[inst["id"]] = count
                        if count >= 2:
                            inst["status"] = "running"
                            inst["ssh_props"] = {
                                "username": "root+vm-" + inst["id"],
                                "host": "5.6.7.8",
                                "port": 2223,
                            }
                    out.append(dict(inst))
                return self._json(handler, out)
            if method == "POST":
                body = json.loads(raw.decode("utf-8") or "{}")
                if not body.get("zone") or not body.get("image_ident"):
                    return self._error(handler, 400, "zone and image_ident are required")
                if body.get("image_ident") == "missing-image":
                    return self._json(handler, [{"id": "", "success": False, "error": "image not found"}])
                count = int(body.get("instance_count") or 1)
                results = []
                for _ in range(count):
                    index = sum(1 for x in self.state.instances if x["id"].startswith("inst-new-")) + 1
                    iid = f"inst-new-{index}"
                    gpu_model = body.get("gpu_model")
                    if not gpu_model:
                        gpu_model = "H800" if body.get("gpu_model_id") == 7 else ("CPU" if body.get("gpu_model_id") == 9 else "UNKNOWN")
                    self.state.instances.append(
                        {
                            "id": iid,
                            "gpu_model": gpu_model,
                            "zone": body.get("zone"),
                            "gpu_num": body.get("gpu_num") or 1,
                            "billing_type": "pay_as_you_go",
                            "system_disk_rate": 0.0,
                            "data_disk_rate": 0.0,
                            "ssh_props": {},
                            "status": "pending",
                            "created_at": 1774601072000,
                        }
                    )
                    results.append({"id": iid, "success": True})
                return self._json(handler, results)
            return self._error(handler, 405, "method not allowed")

        if path in (
            "/v1/compute/instances/start",
            "/v1/compute/instances/shutdown",
            "/v1/compute/instances/reboot",
            "/v1/compute/instances/delete",
        ) and method == "POST":
            ids = [x for x in (query.get("ids") or "").split(",") if x]
            results = []
            for iid in ids:
                inst = next((x for x in self.state.instances if x["id"] == iid), None)
                if inst is None:
                    results.append({"id": iid, "success": False, "error": "instance not found"})
                    continue
                if path.endswith("/start"):
                    inst["status"] = "running"
                    if not inst.get("ssh_props"):
                        inst["ssh_props"] = {
                            "ssh_user": "root+vm-" + iid,
                            "ssh_host": "5.6.7.8",
                            "ssh_port": 2223,
                        }
                elif path.endswith("/shutdown"):
                    inst["status"] = "stopped"
                elif path.endswith("/reboot"):
                    inst["status"] = "running"
                elif path.endswith("/delete"):
                    self.state.instances.remove(inst)
                results.append({"id": iid, "success": True})
            return self._json(handler, results)

        if path == "/v1/compute/instances/change-pass" and method == "POST":
            body = json.loads(raw.decode("utf-8") or "{}")
            ids = [x for x in (body.get("ids") or "").split(",") if x]
            if not body.get("password"):
                return self._error(handler, 400, "password required")
            return self._json(handler, [{"id": iid, "success": True} for iid in ids])

        if path == "/v1/compute/instances/jupyter-token" and method == "GET":
            ids = [x for x in (query.get("ids") or "").split(",") if x]
            return self._json(
                handler,
                [{"id": iid, "success": True, "data": "jupyter-" + iid} for iid in ids],
            )

        if path == "/v1/compute/instances/ports":
            body = json.loads(raw.decode("utf-8") or "{}")
            ids = [x for x in (body.get("ids") or "").split(",") if x]
            if method == "POST":
                ports = body.get("ports") or []
                results = []
                for iid in ids:
                    mapped = [
                        {
                            "protocol": p.get("protocol", "HTTP"),
                            "port": p.get("port"),
                            "url": f"https://{iid}-{p.get('port')}.example.com",
                        }
                        for p in ports
                        if isinstance(p, dict)
                    ]
                    results.append({"id": iid, "success": True, "ports": mapped})
                return self._json(handler, results)
            if method == "DELETE":
                return self._json(handler, [{"id": iid, "success": True} for iid in ids])

        return self._error(handler, 404, "not found")


class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def _handle(self):
        self.server.app.handle(self)

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class FileHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        self.server.state.records.append(
            {
                "path": path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            }
        )
        files = {
            "/files/img.png": (TINY_PNG, "image/png"),
            "/files/v.mp4": (TINY_MP4, "video/mp4"),
            "/files/a.mp3": (TINY_MP3, "audio/mpeg"),
            "/files/echo.json": (json.dumps({"from": "cdn"}).encode(), "application/json"),
        }
        entry = files.get(path)
        if not entry:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload, ctype = entry
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class CliTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = MockApp()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        cls.httpd.app = cls.app
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.files_state = FileServerState()
        cls.files_httpd = ThreadingHTTPServer(("127.0.0.1", 0), FileHandler)
        cls.files_httpd.state = cls.files_state
        cls.files_thread = threading.Thread(target=cls.files_httpd.serve_forever, daemon=True)
        cls.files_thread.start()
        cls.root_url = f"http://127.0.0.1:{cls.port}"
        cls.base_url = f"{cls.root_url}/v1"
        cls.files_root = f"http://127.0.0.1:{cls.files_httpd.server_address[1]}"
        cls.app.root_url = cls.root_url
        cls.app.base_url = cls.base_url
        cls.app.files_root = cls.files_root

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.files_httpd.shutdown()
        cls.files_httpd.server_close()
        cls.files_thread.join(timeout=5)

    def setUp(self):
        self.app.state.reset()
        self.app.single_task_item = False
        self.files_state.reset()
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="moark-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def env(self, extra=None, with_key=True, with_base_url=True):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("MOARK_") and k not in ("GITEE_AI_API_KEY", "NO_COLOR")
        }
        env["PYTHONPATH"] = SRC
        env["MOARK_CONFIG_DIR"] = os.path.join(self.tmp, "config")
        if with_base_url:
            env["MOARK_BASE_URL"] = self.base_url
        if with_key:
            env["MOARK_API_KEY"] = "test-key"
        env["MOARK_MARKET_BASE_URL"] = self.root_url
        if extra:
            env.update(extra)
        return env

    def run_cli(
        self, *args, env_extra=None, with_key=True, with_base_url=True, input_text=None, cwd=None
    ):
        return subprocess.run(
            [PYTHON, "-m", "moark_cli", *args],
            env=self.env(env_extra, with_key=with_key, with_base_url=with_base_url),
            cwd=cwd or self.tmp,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def ok(self, proc):
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        return proc

    def make_fake_ssh(self):
        bindir = os.path.join(self.tmp, "fakebin")
        os.makedirs(bindir, exist_ok=True)
        script = (
            "#!/bin/sh\n"
            "{\n"
            "  printf 'argv:'\n"
            "  for a in \"$@\"; do printf ' %s' \"$a\"; done\n"
            "  printf '\\n'\n"
            "  if [ -n \"$SSH_ASKPASS\" ]; then\n"
            "    printf 'askpass:%s\\n' \"$(\"$SSH_ASKPASS\")\"\n"
            "    printf 'askpass_req:%s\\n' \"$SSH_ASKPASS_REQUIRE\"\n"
            "  fi\n"
            "} >> \"$FAKE_LOG\"\n"
            "exit \"${FAKE_EXIT_CODE:-0}\"\n"
        )
        for name in ("ssh", "scp"):
            path = os.path.join(bindir, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(script)
            os.chmod(path, 0o700)
        log = os.path.join(self.tmp, "fake.log")
        env = {"PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "FAKE_LOG": log}
        return env, log

    def run_ssh_cli(self, *args, fake_exit=0, env_extra=None, input_text=None, with_key=True):
        fake_env, log = self.make_fake_ssh()
        merged = dict(fake_env)
        merged["FAKE_EXIT_CODE"] = str(fake_exit)
        if env_extra:
            merged.update(env_extra)
        proc = self.run_cli(*args, env_extra=merged, input_text=input_text, with_key=with_key)
        log_text = ""
        if os.path.exists(log):
            with open(log, encoding="utf-8") as handle:
                log_text = handle.read()
        return proc, log_text

    def last_json_request(self, path):
        matches = [r for r in self.app.state.requests if r["path"] == path]
        self.assertTrue(matches, f"no request to {path}")
        return json.loads(matches[-1]["body"].decode("utf-8"))


class HelpConfigTests(CliTestCase):
    def test_help_and_version(self):
        proc = self.ok(self.run_cli("--help"))
        self.assertIn("chat", proc.stdout)
        self.assertIn("image-edit", proc.stdout)
        proc = self.ok(self.run_cli("--version"))
        self.assertIn("moark 0.1.0", proc.stdout)
        proc = self.ok(self.run_cli("chat", "--help"))
        self.assertIn("--interactive", proc.stdout)
        proc = self.ok(self.run_cli("config"))
        self.assertIn("show", proc.stdout)

    def test_login_config_show_and_balance(self):
        proc = self.ok(
            self.run_cli(
                "login",
                "test-key",
                "--base-url",
                self.base_url,
                with_key=False,
                with_base_url=False,
            )
        )
        self.assertIn("已保存访问令牌", proc.stdout)
        config_file = os.path.join(self.tmp, "config", "config.json")
        self.assertTrue(os.path.exists(config_file))
        self.assertEqual(os.stat(config_file).st_mode & 0o777, 0o600)
        with open(config_file, encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertEqual(saved["api_key"], "test-key")
        self.assertEqual(saved["base_url"], self.base_url)

        # 使用配置文件中的令牌与 base_url，不设置任何 MOARK_* 环境变量
        proc = self.ok(self.run_cli("balance", with_key=False, with_base_url=False))
        self.assertIn("87.50", proc.stdout)
        self.assertIn("全模型资源包", proc.stdout)

        proc = self.ok(
            self.run_cli("config", "show", "--json", with_key=False, with_base_url=False)
        )
        info = json.loads(proc.stdout)
        self.assertNotIn("test-key", proc.stdout)
        self.assertEqual(info["api_key_source"], "config")
        self.assertEqual(info["base_url"], self.base_url)

        proc = self.ok(self.run_cli("balance", "--json"))
        data = json.loads(proc.stdout)
        self.assertEqual(data["balance"], 87.5)

    def test_login_bad_token_does_not_save(self):
        proc = self.run_cli(
            "login", "wrong-key", "--base-url", self.base_url, with_key=False
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("令牌无效", proc.stderr)
        config_file = os.path.join(self.tmp, "config", "config.json")
        self.assertFalse(os.path.exists(config_file))

    def test_missing_key_and_401_error(self):
        proc = self.run_cli("balance", with_key=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未配置访问令牌", proc.stderr)
        proc = self.run_cli("balance", env_extra={"MOARK_API_KEY": "bad-key"})
        self.assertEqual(proc.returncode, 1)
        self.assertIn("401", proc.stderr)
        self.assertIn("Unauthorized", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_config_set_unset_and_env_precedence(self):
        config_file = os.path.join(self.tmp, "config", "config.json")
        self.ok(self.run_cli("config", "set", "model", "chat-model", with_key=False))
        self.ok(
            self.run_cli(
                "config", "set", "base-url", self.base_url, with_key=False
            )
        )
        self.ok(self.run_cli("config", "set", "reasoning-effort", "high", with_key=False))
        with open(config_file, encoding="utf-8") as handle:
            cfg = json.load(handle)
        self.assertEqual(cfg["model"], "chat-model")
        self.assertEqual(cfg["base_url"], self.base_url)
        self.assertEqual(cfg["reasoning_effort"], "high")
        proc = self.run_cli("config", "set", "base-url", "ftp://bad", with_key=False)
        self.assertEqual(proc.returncode, 1)
        self.ok(self.run_cli("config", "unset", "reasoning-effort", with_key=False))

        # 配置文件里的错误令牌被环境变量覆盖
        self.ok(self.run_cli("config", "set", "api-key", "file-wrong", with_key=False))
        proc = self.ok(
            self.run_cli(
                "balance",
                with_key=False,
                with_base_url=False,
                env_extra={"MOARK_API_KEY": "test-key"},
            )
        )
        self.assertIn("87.50", proc.stdout)
        auth = [r for r in self.app.state.requests if r["path"].endswith("/balance")][-1]["headers"].get("authorization")
        self.assertEqual(auth, "Bearer test-key")

    def test_logout(self):
        self.ok(self.run_cli("login", "test-key", "--base-url", self.base_url, with_key=False))
        self.ok(self.run_cli("logout", with_key=False))
        proc = self.run_cli("balance", with_key=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未配置访问令牌", proc.stderr)


class ModelsTests(CliTestCase):
    def test_models_table_filter_and_json(self):
        proc = self.ok(self.run_cli("models"))
        self.assertIn("chat-model", proc.stdout)
        self.assertIn("image-model", proc.stdout)
        self.assertIn("文本对话", proc.stdout)

        proc = self.ok(self.run_cli("models", "--type", "image"))
        self.assertIn("image-model", proc.stdout)
        self.assertNotIn("chat-model", proc.stdout)

        proc = self.ok(self.run_cli("models", "VIDEO", "--json"))
        data = json.loads(proc.stdout)
        self.assertEqual([m["id"] for m in data["data"]], ["video-model"])

        proc = self.ok(self.run_cli("models", "chat", "--json"))
        self.assertEqual([m["id"] for m in json.loads(proc.stdout)["data"]], ["chat-model"])

        proc = self.ok(self.run_cli("models", "--long", "--limit", "1"))
        self.assertIn("输入 2.00000000", proc.stdout)
        self.assertIn("A chat model for tests", proc.stdout)

        proc = self.ok(self.run_cli("models", "--vendor", "other", "--json"))
        self.assertEqual([m["id"] for m in json.loads(proc.stdout)["data"]], ["video-model"])

        # 公开接口不带令牌也可用
        proc = self.ok(self.run_cli("models", "--json", with_key=False))
        self.assertEqual(len(json.loads(proc.stdout)["data"]), 3)

    def test_capabilities(self):
        proc = self.ok(self.run_cli("capabilities"))
        self.assertIn("chat-model", proc.stdout)
        self.assertIn("low/high", proc.stdout)
        proc = self.ok(self.run_cli("capabilities", "--json"))
        self.assertEqual(json.loads(proc.stdout)["models"][0]["slug"], "chat-model")


class ChatTests(CliTestCase):
    def test_stream_chat_plain(self):
        proc = self.ok(self.run_cli("chat", "-m", "chat-model", "hi"))
        self.assertEqual(proc.stdout, "Hello world\n")
        self.assertNotIn("thinking...", proc.stderr)
        self.assertEqual(proc.stderr, "")
        body = self.last_json_request("/v1/chat/completions")
        self.assertEqual(body["model"], "chat-model")
        self.assertIs(body["stream"], True)
        self.assertEqual(body["messages"], [{"role": "user", "content": "hi"}])

    def test_stream_chat_reasoning_usage_and_params(self):
        proc = self.ok(
            self.run_cli(
                "chat",
                "-m",
                "chat-model",
                "-s",
                "be nice",
                "--temperature",
                "0.5",
                "--top-p",
                "0.9",
                "--max-tokens",
                "100",
                "--show-reasoning",
                "--usage",
                "-P",
                "top_k=20",
                "-P",
                "flag=true",
                "-P",
                "name=abc",
                "hi",
            )
        )
        self.assertEqual(proc.stdout, "Hello world\n")
        self.assertIn("thinking...", proc.stderr)
        self.assertIn("[tokens]", proc.stderr)
        body = self.last_json_request("/v1/chat/completions")
        self.assertEqual(body["temperature"], 0.5)
        self.assertEqual(body["top_p"], 0.9)
        self.assertEqual(body["max_tokens"], 100)
        self.assertEqual(body["top_k"], 20)
        self.assertIs(body["flag"], True)
        self.assertEqual(body["name"], "abc")
        self.assertEqual(body["messages"][0], {"role": "system", "content": "be nice"})
        self.assertEqual(body["messages"][-1], {"role": "user", "content": "hi"})

    def test_nonstream_json_and_stdin(self):
        proc = self.ok(self.run_cli("chat", "-m", "chat-model", "--json", "hi"))
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["choices"][0]["message"]["content"], "Hello world")
        body = self.last_json_request("/v1/chat/completions")
        self.assertIs(body["stream"], False)

        proc = self.ok(
            self.run_cli("chat", "-m", "chat-model", input_text="piped prompt")
        )
        self.assertEqual(proc.stdout, "Hello world\n")
        body = self.last_json_request("/v1/chat/completions")
        self.assertEqual(body["messages"][-1]["content"], "piped prompt")

        proc = self.ok(self.run_cli("chat", "-m", "chat-model", "--no-stream", "hi"))
        self.assertEqual(proc.stdout, "Hello world\n")
        self.assertIs(self.last_json_request("/v1/chat/completions")["stream"], False)

        proc = self.ok(
            self.run_cli("chat", "-m", "chat-model", "--usage", "--json", "hi")
        )
        self.assertIn("usage", json.loads(proc.stdout))

    def test_chat_requires_model_with_config_default(self):
        proc = self.run_cli("chat", "hi")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未指定模型", proc.stderr)
        self.ok(self.run_cli("config", "set", "model", "chat-model", with_key=False))
        proc = self.ok(self.run_cli("chat", "hi"))
        self.assertEqual(proc.stdout, "Hello world\n")

    def test_chat_image_data_url(self):
        image_path = os.path.join(self.tmp, "pic.png")
        with open(image_path, "wb") as handle:
            handle.write(TINY_PNG)
        proc = self.ok(
            self.run_cli("chat", "-m", "chat-model", "--image", image_path, "describe")
        )
        self.assertEqual(proc.stdout, "Hello world\n")
        body = self.last_json_request("/v1/chat/completions")
        content = body["messages"][-1]["content"]
        self.assertIsInstance(content, list)
        self.assertEqual(content[0], {"type": "text", "text": "describe"})
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(content[1]["type"], "image_url")

        proc = self.ok(
            self.run_cli(
                "chat", "-m", "chat-model", "--image", "https://example.com/a.png", "x"
            )
        )
        body = self.last_json_request("/v1/chat/completions")
        self.assertEqual(
            body["messages"][-1]["content"][1]["image_url"]["url"],
            "https://example.com/a.png",
        )

    def test_interactive_repl(self):
        proc = self.ok(
            self.run_cli(
                "chat",
                "-m",
                "chat-model",
                "-i",
                input_text="hello\n/model other-model\n/clear\nbye\n/exit\n",
            )
        )
        self.assertIn("Hello world", proc.stdout)
        self.assertIn("当前模型: other-model", proc.stdout)
        chat_requests = self.app.state.find("/v1/chat/completions")
        self.assertEqual(len(chat_requests), 2)
        first = json.loads(chat_requests[0]["body"].decode())
        second = json.loads(chat_requests[1]["body"].decode())
        self.assertEqual(first["model"], "chat-model")
        self.assertEqual(first["messages"], [{"role": "user", "content": "hello"}])
        self.assertEqual(second["model"], "other-model")
        self.assertEqual(second["messages"], [{"role": "user", "content": "bye"}])

    def test_empty_prompt_errors(self):
        proc = self.run_cli("chat", "-m", "chat-model", input_text="")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("缺少提示词", proc.stderr)


class ImageTests(CliTestCase):
    def test_image_b64_save_and_json(self):
        proc = self.ok(self.run_cli("image", "-m", "image-model", "a cat", "-o", "cat.png"))
        saved = os.path.join(self.tmp, "cat.png")
        self.assertEqual(proc.stdout.strip(), saved)
        with open(saved, "rb") as handle:
            self.assertEqual(handle.read(), TINY_PNG)
        body = self.last_json_request("/v1/images/generations")
        self.assertEqual(body, {"model": "image-model", "prompt": "a cat"})

        proc = self.ok(self.run_cli("image", "-m", "image-model", "cat", "--json"))
        payload = json.loads(proc.stdout)
        self.assertIn("b64_json", payload["data"][0])

        proc = self.run_cli("image", "-m", "image-model", "cat", "--json", "-o", "x.png")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("不能同时使用", proc.stderr)

    def test_image_url_download_without_auth_leak(self):
        proc = self.ok(
            self.run_cli("image", "-m", "image-model", "url please", "-o", "from-url.png")
        )
        saved = os.path.join(self.tmp, "from-url.png")
        self.assertEqual(proc.stdout.strip(), saved)
        with open(saved, "rb") as handle:
            self.assertEqual(handle.read(), TINY_PNG)
        file_requests = self.files_state.find("/files/img.png")
        self.assertTrue(file_requests)
        self.assertNotIn("authorization", file_requests[-1]["headers"])

    def test_image_default_name_and_count(self):
        naming = os.path.join(self.tmp, "naming")
        os.makedirs(naming)
        first = self.ok(self.run_cli("image", "-m", "image-model", "cat", cwd=naming)).stdout.strip()
        second = self.ok(self.run_cli("image", "-m", "image-model", "cat", cwd=naming)).stdout.strip()
        names = sorted(n for n in os.listdir(naming) if n.startswith("moark-image-") and n.endswith(".png"))
        self.assertEqual(len(names), 2, (first, second, names))
        self.assertNotEqual(first, second)
        self.assertTrue(os.path.exists(first) and os.path.exists(second))

        workdir = os.path.join(self.tmp, "multi")
        os.makedirs(workdir)
        proc = self.ok(
            self.run_cli(
                "image", "-m", "image-model", "cat", "-n", "2", "-o", "out.png", cwd=workdir
            )
        )
        self.assertEqual(
            proc.stdout.strip().splitlines(),
            [os.path.join(workdir, "out-1.png"), os.path.join(workdir, "out-2.png")],
        )
        self.assertEqual(self.last_json_request("/v1/images/generations")["n"], 2)

    def test_image_edit_multipart_and_url(self):
        image_path = os.path.join(self.tmp, "src.png")
        mask_path = os.path.join(self.tmp, "mask.png")
        for path in (image_path, mask_path):
            with open(path, "wb") as handle:
                handle.write(TINY_PNG)
        proc = self.ok(
            self.run_cli(
                "image-edit",
                "-m",
                "image-model",
                "-i",
                image_path,
                "--mask",
                mask_path,
                "make it blue",
                "-o",
                "out.png",
            )
        )
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "out.png")))
        req = [r for r in self.app.state.requests if r["path"] == "/v1/images/edits"][-1]
        self.assertTrue(req["headers"]["content-type"].startswith("multipart/form-data"))
        raw = req["body"]
        self.assertIn(b'name="model"', raw)
        self.assertIn(b"image-model", raw)
        self.assertIn(b'filename="src.png"', raw)
        self.assertIn(b'filename="mask.png"', raw)
        self.assertIn("make it blue".encode("utf-8"), raw)

        proc = self.ok(
            self.run_cli(
                "image-edit", "-m", "image-model", "-i", "https://example.com/a.png", "x", "--json"
            )
        )
        self.assertIn("b64_json", json.loads(proc.stdout)["data"][0])
        req = [r for r in self.app.state.requests if r["path"] == "/v1/images/edits"][-1]
        self.assertIn(b"https://example.com/a.png", req["body"])

        proc = self.run_cli("image-edit", "-m", "image-model", "x")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("缺少输入图片", proc.stderr)


class AudioTests(CliTestCase):
    def test_tts_blob_and_url(self):
        proc = self.ok(self.run_cli("tts", "-m", "tts-model", "hello", "-o", "out.mp3"))
        self.assertEqual(proc.stdout.strip(), os.path.join(self.tmp, "out.mp3"))
        with open(os.path.join(self.tmp, "out.mp3"), "rb") as handle:
            self.assertEqual(handle.read(), TINY_MP3)
        body = self.last_json_request("/v1/audio/speech")
        self.assertEqual(body["model"], "tts-model")
        self.assertEqual(body["input"], "hello")
        self.assertEqual(body["response_data_format"], "blob")

        proc = self.ok(self.run_cli("tts", "-m", "tts-model", "hello"))
        names = [n for n in os.listdir(self.tmp) if n.startswith("moark-tts-") and n.endswith(".mp3")]
        self.assertEqual(len(names), 1, proc.stdout)

        proc = self.ok(
            self.run_cli(
                "tts", "-m", "tts-model", "hello", "-P", "response_data_format=url", "-o", "from-url.mp3"
            )
        )
        with open(os.path.join(self.tmp, "from-url.mp3"), "rb") as handle:
            self.assertEqual(handle.read(), TINY_MP3)
        self.assertEqual(self.last_json_request("/v1/audio/speech")["response_data_format"], "url")

        proc = self.ok(self.run_cli("tts", "-m", "tts-model", "-o", "p.mp3", input_text="piped text"))
        self.assertEqual(self.last_json_request("/v1/audio/speech")["input"], "piped text")

    def test_asr_multipart_and_output(self):
        audio_path = os.path.join(self.tmp, "audio.mp3")
        with open(audio_path, "wb") as handle:
            handle.write(TINY_MP3)
        proc = self.ok(self.run_cli("asr", "-m", "asr-model", audio_path, "--language", "zh"))
        self.assertEqual(proc.stdout, "你好世界\n")
        req = [r for r in self.app.state.requests if r["path"] == "/v1/audio/transcriptions"][-1]
        self.assertTrue(req["headers"]["content-type"].startswith("multipart/form-data"))
        raw = req["body"]
        self.assertIn(b'filename="audio.mp3"', raw)
        self.assertIn(b'name="language"', raw)
        self.assertIn(b"asr-model", raw)

        proc = self.ok(self.run_cli("asr", "-m", "asr-model", audio_path, "--json"))
        self.assertEqual(json.loads(proc.stdout)["text"], "你好世界")

        out_path = os.path.join(self.tmp, "out.txt")
        proc = self.ok(self.run_cli("asr", "-m", "asr-model", audio_path, "-o", out_path))
        self.assertEqual(proc.stdout.strip(), out_path)
        with open(out_path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "你好世界")

        proc = self.run_cli("asr", "-m", "asr-model", os.path.join(self.tmp, "missing.mp3"))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("无法读取文件", proc.stderr)


class VideoAndTaskTests(CliTestCase):
    def test_video_wait_success_download(self):
        proc = self.ok(
            self.run_cli(
                "video",
                "-m",
                "video-model",
                "a cat",
                "-o",
                "out.mp4",
                "--interval",
                "0.01",
                "--wait-timeout",
                "10",
            )
        )
        saved = os.path.join(self.tmp, "out.mp4")
        self.assertEqual(proc.stdout.strip(), saved)
        with open(saved, "rb") as handle:
            self.assertEqual(handle.read(), TINY_MP4)
        self.assertIn("任务 t1: waiting", proc.stderr)
        self.assertIn("任务 t1: success", proc.stderr)
        body = self.last_json_request("/v1/async/videos/generations")
        self.assertEqual(body, {"model": "video-model", "prompt": "a cat"})
        self.assertEqual(len(self.app.state.find("/v1/task/t1/status")), 3)

    def test_video_no_wait_and_json(self):
        proc = self.ok(self.run_cli("video", "-m", "video-model", "a cat", "--no-wait"))
        self.assertEqual(proc.stdout.strip(), "t1")
        self.assertIn("moark task wait t1", proc.stderr)
        self.assertEqual(len(self.app.state.find("/v1/async/videos/generations")), 1)
        self.assertEqual(len(self.app.state.find("/v1/task/t1/status")), 0)

        proc = self.ok(
            self.run_cli("video", "-m", "video-model", "a cat", "--no-wait", "--json")
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["task_id"], "t1")

        before = len(self.app.state.find("/v1/async/videos/generations"))
        proc = self.run_cli(
            "video", "-m", "video-model", "a cat", "--json", "-o", "x.mp4"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("不能同时使用", proc.stderr)
        self.assertEqual(len(self.app.state.find("/v1/async/videos/generations")), before)

        proc = self.ok(
            self.run_cli(
                "video",
                "-m",
                "video-model",
                "a cat",
                "--json",
                "--interval",
                "0.01",
                "--wait-timeout",
                "10",
            )
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["task_id"], "t1")
        self.assertEqual(payload["status"], "success")
        self.assertEqual(self.files_state.find("/files/v.mp4"), [])

    def test_video_image_to_video_multipart_and_url(self):
        image_path = os.path.join(self.tmp, "first.png")
        with open(image_path, "wb") as handle:
            handle.write(TINY_PNG)
        self.ok(
            self.run_cli(
                "video",
                "-m",
                "video-model",
                "--image",
                image_path,
                "move",
                "--no-wait",
            )
        )
        req = [r for r in self.app.state.requests if r["path"] == "/v1/async/videos/image-to-video"][-1]
        self.assertTrue(req["headers"]["content-type"].startswith("multipart/form-data"))
        self.assertIn(b'filename="first.png"', req["body"])

        self.ok(
            self.run_cli(
                "video",
                "-m",
                "video-model",
                "--image",
                "https://example.com/first.png",
                "move",
                "--no-wait",
            )
        )
        req = [r for r in self.app.state.requests if r["path"] == "/v1/async/videos/image-to-video"][-1]
        body = json.loads(req["body"].decode())
        self.assertEqual(body["image_url"], "https://example.com/first.png")
        self.assertEqual(body["model"], "video-model")

    def test_video_failure(self):
        proc = self.run_cli(
            "video",
            "-m",
            "video-model",
            "please fail",
            "--interval",
            "0.01",
            "--wait-timeout",
            "10",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("t2", proc.stderr)
        self.assertIn("failure", proc.stderr)
        self.assertIn("content violation", proc.stderr)

    def test_video_timeout_points_to_task_wait(self):
        # t1 需要 3 次轮询；超时设为 0 立即失败并提示 task wait
        proc = self.run_cli(
            "video", "-m", "video-model", "a cat", "--interval", "0.01", "--wait-timeout", "0"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("moark task wait t1", proc.stderr)

    def test_task_commands(self):
        # status 首次为 waiting（每个用例前重置 polls）
        proc = self.ok(self.run_cli("task", "status", "t1"))
        self.assertEqual(proc.stdout.strip(), "waiting")
        proc = self.ok(self.run_cli("task", "status", "t1", "--json"))
        self.assertEqual(json.loads(proc.stdout), "in_progress")
        proc = self.ok(self.run_cli("task", "status", "t1"))
        self.assertEqual(proc.stdout.strip(), "success")

        proc = self.ok(self.run_cli("task", "show", "t2"))
        record = json.loads(proc.stdout)
        self.assertEqual(record["error"], "content violation")

        proc = self.ok(self.run_cli("task", "cancel", "t1"))
        self.assertEqual(json.loads(proc.stdout)["status"], "cancelled")

        proc = self.ok(self.run_cli("task", "quota"))
        self.assertIn("可用配额: 3", proc.stdout)
        self.assertIn("最大并发: 5", proc.stdout)
        proc = self.ok(self.run_cli("task", "quota", "--json"))
        self.assertEqual(json.loads(proc.stdout)["max_concurrency"], 5)

        proc = self.ok(self.run_cli("task", "list", "--page", "2", "--size", "5"))
        self.assertIn("t1", proc.stdout)
        self.assertIn("CNY", proc.stdout)
        req = self.app.state.find("/v1/tasks")[-1]
        self.assertEqual(req["query"], {"page": "2", "size": "5"})

        proc = self.ok(self.run_cli("task", "result", "t1", "-o", "res.mp4"))
        saved = os.path.join(self.tmp, "res.mp4")
        self.assertEqual(proc.stdout.strip(), saved)
        with open(saved, "rb") as handle:
            self.assertEqual(handle.read(), TINY_MP4)
        proc = self.ok(self.run_cli("task", "result", "t1", "--json"))
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["task_id"], "t1")
        self.assertIn("video_url", payload["output"])

        proc = self.ok(
            self.run_cli(
                "task", "wait", "t1", "-o", "wait.mp4", "--interval", "0.01", "--wait-timeout", "10"
            )
        )
        self.assertEqual(proc.stdout.strip(), os.path.join(self.tmp, "wait.mp4"))

        proc = self.run_cli("task", "wait", "t2", "--interval", "0.01", "--wait-timeout", "10")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("content violation", proc.stderr)

        proc = self.run_cli("task", "result", "t2")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("task is not successful", proc.stderr)


class VectorAndApiTests(CliTestCase):
    def test_embed_single_multi_and_stdin(self):
        proc = self.ok(self.run_cli("embed", "-m", "embed-model", "hello"))
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["data"][0]["embedding"], [0.1, 0.2, 0.3])
        body = self.last_json_request("/v1/embeddings")
        self.assertEqual(body["input"], "hello")
        self.assertEqual(body["model"], "embed-model")

        proc = self.ok(
            self.run_cli("embed", "-m", "embed-model", "a", "b", "--dimensions", "512")
        )
        body = self.last_json_request("/v1/embeddings")
        self.assertEqual(body["input"], ["a", "b"])
        self.assertEqual(body["dimensions"], 512)

        proc = self.ok(self.run_cli("embed", "-m", "embed-model", input_text="line1\nline2\n"))
        body = self.last_json_request("/v1/embeddings")
        self.assertEqual(body["input"], ["line1", "line2"])

        lines_path = os.path.join(self.tmp, "lines.txt")
        with open(lines_path, "w", encoding="utf-8") as handle:
            handle.write("f1\nf2\n")
        proc = self.ok(self.run_cli("embed", "-m", "embed-model", "--file", lines_path))
        body = self.last_json_request("/v1/embeddings")
        self.assertEqual(body["input"], ["f1", "f2"])

    def test_rerank_args_stdin_and_json(self):
        proc = self.ok(
            self.run_cli("rerank", "-m", "rerank-model", "query", "doc a", "doc b", "--top-n", "1")
        )
        self.assertIn("doc b", proc.stdout)
        self.assertNotIn("doc a", proc.stdout)
        body = self.last_json_request("/v1/rerank")
        self.assertEqual(body["documents"], ["doc a", "doc b"])
        self.assertEqual(body["top_n"], 1)

        proc = self.ok(
            self.run_cli(
                "rerank", "-m", "rerank-model", "query", input_text="first\ndoc b\n"
            )
        )
        body = self.last_json_request("/v1/rerank")
        self.assertEqual(body["documents"], ["first", "doc b"])

        proc = self.ok(self.run_cli("rerank", "-m", "rerank-model", "query", "doc a", "doc b", "--json"))
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["results"][0]["index"], 1)


class ApiTests(CliTestCase):
    def test_api_get_query_headers_and_no_auth(self):
        proc = self.ok(
            self.run_cli(
                "api", "GET", "/models", "-q", "include_details=false", "--no-auth"
            )
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["object"], "list")
        req = self.app.state.find("/v1/models")[-1]
        self.assertEqual(req["query"], {"include_details": "false"})
        self.assertNotIn("authorization", req["headers"])

        proc = self.ok(
            self.run_cli(
                "api", "GET", "/tasks", "-H", "X-Test: abc", "-q", "page=1"
            )
        )
        req = self.app.state.find("/v1/tasks")[-1]
        self.assertEqual(req["headers"]["x-test"], "abc")
        self.assertEqual(req["headers"]["authorization"], "Bearer test-key")
        self.assertEqual(req["query"], {"page": "1"})

    def test_api_post_data_file_and_errors(self):
        proc = self.ok(
            self.run_cli(
                "api", "POST", "/embeddings", "-d", '{"model":"m","input":"x"}'
            )
        )
        self.assertEqual(json.loads(proc.stdout)["object"], "list")
        body = self.last_json_request("/v1/embeddings")
        self.assertEqual(body, {"model": "m", "input": "x"})

        body_path = os.path.join(self.tmp, "body.json")
        with open(body_path, "w", encoding="utf-8") as handle:
            json.dump({"model": "m2", "input": "y"}, handle)
        self.ok(self.run_cli("api", "POST", "/embeddings", "-d", "@" + body_path))
        self.assertEqual(self.last_json_request("/v1/embeddings")["model"], "m2")

        proc = self.run_cli("api", "POST", "/embeddings", "-d", "{bad")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("不是合法 JSON", proc.stderr)

        proc = self.run_cli("api", "GET", "/nope")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("HTTP 404", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

        proc = self.ok(self.run_cli("api", "GET", "/models", "--raw"))
        self.assertEqual(json.loads(proc.stdout)["object"], "list")
        self.assertNotIn("\n  ", proc.stdout)


class RobustnessTests(CliTestCase):
    def test_p_reserved_core_fields(self):
        proc = self.ok(
            self.run_cli("chat", "-m", "chat-model", "--json", "-P", "stream=true", "hi")
        )
        self.assertEqual(
            json.loads(proc.stdout)["choices"][0]["message"]["content"], "Hello world"
        )
        body = self.last_json_request("/v1/chat/completions")
        self.assertIs(body["stream"], False)
        self.assertEqual(body["model"], "chat-model")

        proc = self.ok(
            self.run_cli("chat", "-m", "chat-model", "--no-stream", "-P", "stream=true", "hi")
        )
        self.assertEqual(proc.stdout, "Hello world\n")
        self.assertIs(self.last_json_request("/v1/chat/completions")["stream"], False)

        self.ok(self.run_cli("chat", "-m", "chat-model", "-P", "model=other", "hi"))
        self.assertEqual(self.last_json_request("/v1/chat/completions")["model"], "chat-model")

    def test_interactive_rejects_unsupported_flags(self):
        proc = self.run_cli("chat", "-m", "chat-model", "-i", "--json", input_text="/exit\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--json", proc.stderr)
        proc = self.run_cli(
            "chat", "-m", "chat-model", "-i", "--no-stream", input_text="/exit\n"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--no-stream", proc.stderr)

    def test_base64_urlsafe_and_invalid(self):
        sys.path.insert(0, SRC)
        from moark_cli.errors import CliError
        from moark_cli.files import decode_base64

        raw = bytes(range(256))
        self.assertEqual(decode_base64(base64.urlsafe_b64encode(raw).decode()), raw)
        with self.assertRaises(CliError):
            decode_base64("!!!not-base64!!!")

    def test_write_errors_are_clean(self):
        proc = self.run_cli("image", "-m", "image-model", "cat", "-o", "/dev/null/x.png")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("无法写入文件", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_tts_asr_directory_outputs(self):
        outdir = os.path.join(self.tmp, "audio-out")
        os.makedirs(outdir)
        proc = self.ok(self.run_cli("tts", "-m", "tts-model", "hello", "-o", outdir))
        saved = proc.stdout.strip()
        self.assertEqual(os.path.dirname(saved), outdir)
        self.assertTrue(os.path.basename(saved).startswith("moark-tts-"))
        self.assertTrue(saved.endswith(".mp3"))
        self.assertTrue(os.path.exists(saved))

        trailing = os.path.join(self.tmp, "newdir") + os.sep
        proc = self.ok(self.run_cli("tts", "-m", "tts-model", "hello", "-o", trailing))
        saved = proc.stdout.strip()
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "newdir")))
        self.assertTrue(saved.startswith(os.path.join(self.tmp, "newdir") + os.sep))
        self.assertTrue(os.path.exists(saved))

        audio_path = os.path.join(self.tmp, "audio.mp3")
        with open(audio_path, "wb") as handle:
            handle.write(TINY_MP3)
        proc = self.ok(self.run_cli("asr", "-m", "asr-model", audio_path, "-o", outdir))
        saved_asr = proc.stdout.strip()
        self.assertTrue(os.path.basename(saved_asr).startswith("moark-asr-"))
        self.assertTrue(saved_asr.endswith(".txt"))
        with open(saved_asr, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "你好世界")

        proc = self.ok(self.run_cli("asr", "-m", "asr-model", audio_path, "-o", "-"))
        self.assertEqual(proc.stdout, "你好世界\n")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "-")))

    def test_url_inputs_for_asr_and_mask(self):
        proc = self.ok(self.run_cli("asr", "-m", "asr-model", "https://example.com/a.mp3"))
        self.assertEqual(proc.stdout, "你好世界\n")
        req = self.app.state.find("/v1/audio/transcriptions")[-1]
        self.assertIn(b'name="file"', req["body"])
        self.assertIn(b"https://example.com/a.mp3", req["body"])
        self.assertNotIn(b"filename=", req["body"])

        self.ok(
            self.run_cli(
                "image-edit",
                "-m",
                "image-model",
                "-i",
                "https://example.com/a.png",
                "--mask",
                "https://example.com/m.png",
                "x",
                "--json",
            )
        )
        req = self.app.state.find("/v1/images/edits")[-1]
        self.assertIn(b"https://example.com/a.png", req["body"])
        self.assertIn(b"https://example.com/m.png", req["body"])
        self.assertNotIn(b"filename=", req["body"])

    def test_parameter_errors_are_clean(self):
        proc = self.run_cli("balance", "--timeout", "-1")
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn("Traceback", proc.stderr)

        proc = self.run_cli("api", "GET", "/models", "-H", "X-Bad: a\nb", "--no-auth")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("换行符", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

        proc = self.run_cli("api", "GET", "/path with space", "--no-auth")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("moark: 错误", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_remote_disconnect_is_clean(self):
        proc = self.run_cli("api", "GET", "/close")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("moark: 错误", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_redirect_auth_scope(self):
        proc = self.ok(self.run_cli("api", "GET", "/redirect-same"))
        self.assertEqual(json.loads(proc.stdout)["object"], "list")
        models_reqs = self.app.state.find("/v1/models")
        self.assertEqual(models_reqs[-1]["headers"].get("authorization"), "Bearer test-key")

        proc = self.ok(self.run_cli("api", "GET", "/redirect-cross"))
        self.assertEqual(json.loads(proc.stdout), {"from": "cdn"})
        cdn = self.files_state.find("/files/echo.json")
        self.assertTrue(cdn)
        self.assertNotIn("authorization", cdn[-1]["headers"])

    def test_wait_timeout_bounds_slow_status(self):
        start = time.time()
        proc = self.run_cli(
            "task", "wait", "slow", "--interval", "0.05", "--wait-timeout", "0.4"
        )
        elapsed = time.time() - start
        self.assertEqual(proc.returncode, 1)
        self.assertLess(elapsed, 1.8)
        self.assertIn("任务 slow 超时", proc.stderr)
        self.assertIn("moark task wait slow", proc.stderr)

    def test_login_api_key_flag_and_env_warning(self):
        proc = self.ok(
            self.run_cli(
                "login",
                "--api-key",
                "test-key",
                "--base-url",
                self.base_url,
                with_key=False,
                with_base_url=False,
            )
        )
        self.assertIn("已保存访问令牌", proc.stdout)
        with open(
            os.path.join(self.tmp, "config", "config.json"), encoding="utf-8"
        ) as handle:
            saved = json.load(handle)
        self.assertEqual(saved["api_key"], "test-key")

        proc = self.ok(self.run_cli("config", "set", "api-key", "file-key"))
        self.assertIn("环境变量", proc.stderr)
        proc = self.ok(self.run_cli("logout"))
        self.assertIn("环境变量", proc.stderr)

    def test_task_list_single_object(self):
        self.app.single_task_item = True
        proc = self.ok(self.run_cli("task", "list"))
        self.assertIn("t1", proc.stdout)
        self.assertIn("success", proc.stdout)

    def test_global_options_and_cli_precedence(self):
        proc = self.ok(
            self.run_cli(
                "--api-key",
                "test-key",
                "--no-color",
                "balance",
                env_extra={"MOARK_API_KEY": "wrong-key"},
            )
        )
        self.assertIn("87.50", proc.stdout)
        req = self.app.state.find("/v1/tokens/packages/balance")[-1]
        self.assertEqual(req["headers"].get("authorization"), "Bearer test-key")
        proc = self.ok(self.run_cli("--no-color", "models", "--limit", "1"))
        self.assertIn("chat-model", proc.stdout)

    def test_mask_secret(self):
        sys.path.insert(0, SRC)
        from moark_cli.config import mask_secret

        self.assertEqual(mask_secret("abcdefghi"), "*********")
        self.assertEqual(mask_secret("abcd1234efgh5678ijkl"), "abcd…ijkl")


class ComputeTests(CliTestCase):
    def test_specs_and_images(self):
        proc = self.ok(self.run_cli("compute", "specs"))
        self.assertIn("H800", proc.stdout)
        self.assertIn("10.50", proc.stdout)
        self.assertIn("CPU", proc.stdout)
        proc = self.ok(self.run_cli("compute", "specs", "--zone", "metax"))
        self.assertIn("MXC500", proc.stdout)
        self.assertNotIn("H800", proc.stdout)
        req = self.app.state.find("/v1/compute/specs")[-1]
        self.assertEqual(req["query"], {"zone": "metax"})
        proc = self.ok(self.run_cli("compute", "specs", "--json"))
        self.assertEqual(len(json.loads(proc.stdout)), 3)

        proc = self.ok(self.run_cli("compute", "images", "--zone", "gitee", "--spec-id", "7"))
        self.assertIn("pytorch-2.5-cu12", proc.stdout)
        self.assertIn("PyTorch 2.5", proc.stdout)
        req = self.app.state.find("/v1/compute/images")[-1]
        self.assertEqual(req["query"], {"zone": "gitee", "gpu_model_id": "7"})
        proc = self.ok(self.run_cli("compute", "images", "--gpu-model", "H800", "--json"))
        self.assertEqual(len(json.loads(proc.stdout)), 2)
        self.assertEqual(
            self.app.state.find("/v1/compute/images")[-1]["query"], {"gpu_model": "H800"}
        )

    def test_list_show_and_ssh(self):
        proc = self.ok(self.run_cli("compute", "list"))
        self.assertIn("inst-1", proc.stdout)
        self.assertIn("运行中", proc.stdout)
        self.assertIn("按量", proc.stdout)
        self.assertIn("inst-2", proc.stdout)
        proc = self.ok(self.run_cli("compute", "ls", "--ids", "inst-2", "--json"))
        payload = json.loads(proc.stdout)
        self.assertEqual([i["id"] for i in payload], ["inst-2"])
        self.assertEqual(
            self.app.state.find("/v1/compute/instances")[-1]["query"], {"ids": "inst-2"}
        )

        proc = self.ok(self.run_cli("compute", "show", "inst-1"))
        inst = json.loads(proc.stdout)
        self.assertEqual(inst["id"], "inst-1")
        self.assertEqual(inst["ssh_props"]["ssh_host"], "1.2.3.4")

        proc = self.ok(self.run_cli("compute", "ssh", "inst-1"))
        self.assertEqual(proc.stdout.strip(), "ssh root+vm-abc@1.2.3.4 -p 2222")

        proc = self.run_cli("compute", "ssh", "missing")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未找到实例", proc.stderr)

        proc = self.ok(self.run_cli("compute", "ssh", "inst-2", "--json"))
        self.assertEqual(json.loads(proc.stdout), {})
        proc = self.run_cli("compute", "ssh", "inst-2")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("暂未提供 SSH 连接信息", proc.stderr)

    def test_create_and_validation(self):
        proc = self.ok(
            self.run_cli(
                "compute",
                "create",
                "--zone",
                "gitee",
                "--spec-id",
                "7",
                "--image",
                "pytorch-2.5-cu12",
                "--gpu-num",
                "2",
                "--gpu-vram",
                "80",
                "--count",
                "2",
                "--same-host",
                "--password",
                "Abcdefgh12345",
            )
        )
        self.assertIn("inst-new-1", proc.stdout)
        self.assertIn("inst-new-2", proc.stdout)
        body = self.last_json_request("/v1/compute/instances")
        self.assertEqual(body["zone"], "gitee")
        self.assertEqual(body["image_ident"], "pytorch-2.5-cu12")
        self.assertEqual(body["gpu_model_id"], 7)
        self.assertEqual(body["gpu_num"], 2)
        self.assertEqual(body["gpu_vram"], 80)
        self.assertEqual(body["instance_count"], 2)
        self.assertIs(body["require_same_host"], True)
        self.assertEqual(body["password"], "Abcdefgh12345")

        proc = self.run_cli("compute", "create", "--zone", "gitee", "--image", "img")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("缺少算力型号", proc.stderr)

        before = len(self.app.state.find("/v1/compute/instances"))
        proc = self.run_cli(
            "compute",
            "create",
            "--zone",
            "gitee",
            "--spec-id",
            "7",
            "--image",
            "img",
            "--password",
            "weakpass",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("12 位", proc.stderr)
        self.assertEqual(len(self.app.state.find("/v1/compute/instances")), before)

        proc = self.run_cli(
            "compute", "create", "--zone", "gitee", "--spec-id", "7", "--image", "missing-image"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("image not found", proc.stdout + proc.stderr)

        proc = self.ok(
            self.run_cli(
                "compute",
                "create",
                "--zone",
                "gitee",
                "--gpu-model",
                "H800",
                "--image",
                "vllm-0.6",
                "--json",
            )
        )
        payload = json.loads(proc.stdout)
        self.assertTrue(payload[0]["success"])
        self.assertEqual(self.last_json_request("/v1/compute/instances")["gpu_model"], "H800")

    def test_create_wait_prints_ssh(self):
        proc = self.ok(
            self.run_cli(
                "compute",
                "create",
                "--zone",
                "gitee",
                "--spec-id",
                "7",
                "--image",
                "pytorch-2.5-cu12",
                "--wait",
                "--interval",
                "0.01",
                "--wait-timeout",
                "10",
            )
        )
        self.assertIn("ssh root+vm-inst-new-1@5.6.7.8 -p 2223", proc.stdout)
        self.assertIn("实例 inst-new-1: pending", proc.stderr)
        self.assertIn("实例 inst-new-1: running", proc.stderr)
        poll_requests = [
            r for r in self.app.state.find("/v1/compute/instances") if r["method"] == "GET"
        ]
        self.assertGreaterEqual(len(poll_requests), 2)
        self.assertEqual(poll_requests[0]["query"], {"ids": "inst-new-1"})

        before = len(self.app.state.find("/v1/compute/instances"))
        proc = self.run_cli(
            "compute",
            "create",
            "--zone",
            "gitee",
            "--spec-id",
            "7",
            "--image",
            "img",
            "--wait",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("不能同时使用", proc.stderr)
        self.assertEqual(len(self.app.state.find("/v1/compute/instances")), before)

    def test_lifecycle_actions(self):
        proc = self.ok(self.run_cli("compute", "start", "inst-2", "--no-gpu"))
        self.assertIn("成功", proc.stdout)
        req = self.app.state.find("/v1/compute/instances/start")[-1]
        self.assertEqual(req["query"], {"ids": "inst-2", "with_gpu": "false"})
        inst2 = next(i for i in self.app.state.instances if i["id"] == "inst-2")
        self.assertEqual(inst2["status"], "running")

        proc = self.ok(self.run_cli("compute", "stop", "inst-1"))
        self.assertIn("成功", proc.stdout)
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/shutdown")[-1]["query"],
            {"ids": "inst-1"},
        )

        proc = self.ok(self.run_cli("compute", "reboot", "inst-1", "inst-2"))
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/reboot")[-1]["query"],
            {"ids": "inst-1,inst-2"},
        )

        proc = self.run_cli("compute", "start", "missing")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("instance not found", proc.stdout)
        self.assertIn("失败", proc.stderr)

        proc = self.ok(self.run_cli("compute", "start", "inst-2", "--json"))
        self.assertIs(json.loads(proc.stdout)[0]["success"], True)

    def test_delete_requires_confirmation(self):
        proc = self.run_cli("compute", "delete", "inst-2")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--yes", proc.stderr)
        self.assertEqual(self.app.state.find("/v1/compute/instances/delete"), [])

        proc = self.ok(self.run_cli("compute", "delete", "inst-2", "-y"))
        self.assertIn("成功", proc.stdout)
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/delete")[-1]["query"],
            {"ids": "inst-2"},
        )
        remaining = [i["id"] for i in self.app.state.instances]
        self.assertNotIn("inst-2", remaining)

    def test_passwd(self):
        proc = self.run_cli(
            "compute", "passwd", "inst-1", "--password", "short"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("12 位", proc.stderr)
        proc = self.run_cli(
            "compute", "passwd", "inst-1", "--password", "alllowercase12345"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("大写字母", proc.stderr)

        proc = self.ok(
            self.run_cli(
                "compute", "passwd", "inst-1", "--password", "Abcdefgh12345"
            )
        )
        self.assertIn("成功", proc.stdout)
        body = self.last_json_request("/v1/compute/instances/change-pass")
        self.assertEqual(
            body, {"ids": "inst-1", "password": "Abcdefgh12345"}
        )

        proc = self.ok(
            self.run_cli(
                "compute",
                "change-pass",
                "inst-1",
                input_text="Abcdefgh12345\n",
            )
        )
        self.assertEqual(
            self.last_json_request("/v1/compute/instances/change-pass")["password"],
            "Abcdefgh12345",
        )

    def test_jupyter_and_ports(self):
        proc = self.ok(self.run_cli("compute", "jupyter", "inst-1"))
        self.assertIn("jupyter-inst-1", proc.stdout)
        proc = self.ok(self.run_cli("compute", "jupyter", "inst-1", "--json"))
        self.assertEqual(json.loads(proc.stdout)[0]["data"], "jupyter-inst-1")

        proc = self.ok(self.run_cli("compute", "ports", "add", "inst-1", "8080", "8000"))
        self.assertIn("https://inst-1-8080.example.com", proc.stdout)
        self.assertIn("https://inst-1-8000.example.com", proc.stdout)
        req = self.app.state.find("/v1/compute/instances/ports")[-1]
        self.assertEqual(req["method"], "POST")
        self.assertEqual(
            json.loads(req["body"].decode()),
            {
                "ids": "inst-1",
                "ports": [
                    {"protocol": "HTTP", "port": 8080},
                    {"protocol": "HTTP", "port": 8000},
                ],
            },
        )

        proc = self.run_cli("compute", "ports", "add", "inst-1", "80")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("1024-29999", proc.stderr)

        proc = self.ok(self.run_cli("compute", "ports", "rm", "inst-1", "8080"))
        req = self.app.state.find("/v1/compute/instances/ports")[-1]
        self.assertEqual(req["method"], "DELETE")
        self.assertEqual(
            json.loads(req["body"].decode()), {"ids": "inst-1", "ports": [8080]}
        )
        self.assertIn("成功", proc.stdout)

    def test_compute_requires_auth(self):
        proc = self.run_cli("compute", "specs", with_key=False)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未配置访问令牌", proc.stderr)

    def test_compute_stock_summary_and_filters(self):
        proc = self.ok(self.run_cli("compute", "stock", with_key=False))
        self.assertIn("曦云 C550", proc.stdout)
        self.assertIn("3/16", proc.stdout)
        self.assertIn("RTX 5090", proc.stdout)
        self.assertIn("MTT S5000", proc.stdout)
        self.assertIn("售罄", proc.stdout)
        self.assertIn("可租", proc.stdout)
        req = self.app.state.find("/api/base/market/products")[-1]
        self.assertEqual(req["query"], {"page": "1", "size": "100"})

        proc = self.ok(self.run_cli("compute", "stock", "--available", with_key=False))
        self.assertIn("曦云 C550", proc.stdout)
        self.assertIn("Ascend 910B2", proc.stdout)
        self.assertNotIn("RTX 5090", proc.stdout)
        self.assertNotIn("MTT S5000", proc.stdout)

        proc = self.ok(self.run_cli("compute", "stock", "--nodes", "--model", "550", with_key=False))
        self.assertIn("node-c550-a", proc.stdout)
        self.assertIn("node-c550-b", proc.stdout)
        self.assertNotIn("node-910b-a", proc.stdout)

        proc = self.ok(self.run_cli("compute", "stock", "--nodes", "--model", "s5000", with_key=False))
        self.assertIn("维护中", proc.stdout)

        proc = self.ok(self.run_cli("compute", "stock", "--json", with_key=False))
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 5)

    def test_save_passwd_and_exec_askpass(self):
        pw = "TestPassw0rd!23"
        proc = self.ok(self.run_cli("compute", "save-passwd", "inst-1", "--password", pw))
        self.assertIn("已保存实例 inst-1", proc.stdout)
        cred_path = os.path.join(self.tmp, "config", "ssh_credentials.json")
        self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)
        with open(cred_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"inst-1": pw})

        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "--", "echo", "hello")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(
            "argv: -p 2222 -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 -o UpdateHostKeys=no root+vm-abc@1.2.3.4 echo hello",
            log,
        )
        self.assertIn("askpass:" + pw, log)
        self.assertIn("askpass_req:force", log)

        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "--", "echo a; echo b")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("echo a; echo b", log)

        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "--", "sh", "-c", "echo hi there")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("sh -c 'echo hi there'", log)

    def test_exec_without_double_dash(self):
        pw = "TestPassw0rd!23"
        self.ok(self.run_cli("compute", "save-passwd", "inst-1", "--password", pw))
        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "echo", "hi")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("echo hi", log)
        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "--stop", "echo", "bye")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("echo bye", log)
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/shutdown")[-1]["query"], {"ids": "inst-1"}
        )

    def test_exec_exit_code_and_stop_on_failure(self):
        pw = "TestPassw0rd!23"
        self.ok(self.run_cli("compute", "save-passwd", "inst-1", "--password", pw))
        proc, log = self.run_ssh_cli(
            "compute", "exec", "inst-1", "--stop", "--", "false", fake_exit=7
        )
        self.assertEqual(proc.returncode, 7)
        self.assertIn(" false", log)
        self.assertIn("已关机实例 inst-1", proc.stderr)
        shutdown_reqs = self.app.state.find("/v1/compute/instances/shutdown")
        self.assertEqual(shutdown_reqs[-1]["query"], {"ids": "inst-1"})
        self.assertEqual(
            next(i for i in self.app.state.instances if i["id"] == "inst-1")["status"], "stopped"
        )

    def test_exec_start_no_gpu_and_stop(self):
        pw = "TestPassw0rd!23"
        self.ok(self.run_cli("compute", "save-passwd", "inst-2", "--password", pw))
        proc, log = self.run_ssh_cli(
            "compute",
            "exec",
            "inst-2",
            "--start",
            "--no-gpu",
            "--stop",
            "--interval",
            "0.01",
            "--wait-timeout",
            "10",
            "--",
            "nvidia-smi",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        start_reqs = self.app.state.find("/v1/compute/instances/start")
        self.assertEqual(start_reqs[-1]["query"], {"ids": "inst-2", "with_gpu": "false"})
        self.assertIn("已发起无卡开机", proc.stderr)
        self.assertIn("root+vm-inst-2@5.6.7.8", log)
        self.assertIn(" -p 2223 ", log)
        self.assertIn("nvidia-smi", log)
        self.assertIn("已关机实例 inst-2", proc.stderr)
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/shutdown")[-1]["query"], {"ids": "inst-2"}
        )
        self.assertEqual(
            next(i for i in self.app.state.instances if i["id"] == "inst-2")["status"], "stopped"
        )

    def test_exec_errors_and_env_password(self):
        proc, log = self.run_ssh_cli("compute", "exec", "inst-2", "--", "echo", "hi")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("当前状态为 stopped", proc.stderr)
        self.assertIn("--start", proc.stderr)
        self.assertEqual(log, "")

        proc, log = self.run_ssh_cli("compute", "exec", "inst-1", "--", "echo", "hi", input_text="")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("未找到实例 inst-1 的 SSH 密码", proc.stderr)
        self.assertEqual(log, "")

        pw = "EnvSecret!98765"
        proc, log = self.run_ssh_cli(
            "compute", "exec", "inst-1", "--", "echo", "hi", env_extra={"MOARK_SSH_PASSWORD": pw}
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("askpass:" + pw, log)

    def test_connect_upload_download(self):
        pw = "TestPassw0rd!23"
        self.ok(self.run_cli("compute", "save-passwd", "inst-1", "--password", pw))
        proc, log = self.run_ssh_cli("compute", "connect", "inst-1", "--stop")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(
            "argv: -t -p 2222 -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 -o UpdateHostKeys=no root+vm-abc@1.2.3.4",
            log,
        )
        self.assertIn("askpass:" + pw, log)
        self.assertIn("已关机实例 inst-1", proc.stderr)
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/shutdown")[-1]["query"], {"ids": "inst-1"}
        )

        self.ok(self.run_cli("compute", "start", "inst-1"))
        local = os.path.join(self.tmp, "local.txt")
        with open(local, "w", encoding="utf-8") as handle:
            handle.write("hello")
        proc, log = self.run_ssh_cli("compute", "upload", "inst-1", "local.txt", "/root/")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("argv: -r -P 2222", log)
        self.assertIn("local.txt root+vm-abc@1.2.3.4:/root/", log)
        self.assertIn("askpass:" + pw, log)

        proc, log = self.run_ssh_cli(
            "compute", "download", "inst-1", "/data/a.txt", "/data/b.txt", "/tmp/out"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(
            "root+vm-abc@1.2.3.4:/data/a.txt root+vm-abc@1.2.3.4:/data/b.txt /tmp/out",
            log,
        )

        proc = self.run_cli("compute", "upload", "inst-1", "missing.txt", "/root/")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("本地路径不存在", proc.stderr)

    def test_passwd_saves_locally_and_no_save(self):
        pw = "TestPassw0rd!23"
        pw2 = "TestPassw0rd!45"
        proc = self.ok(self.run_cli("compute", "passwd", "inst-1", "--password", pw))
        self.assertIn("已保存 SSH 密码到本机凭据", proc.stderr)
        self.assertIn("需重启实例生效", proc.stderr)
        cred_path = os.path.join(self.tmp, "config", "ssh_credentials.json")
        with open(cred_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle).get("inst-1"), pw)
        proc = self.ok(
            self.run_cli("compute", "passwd", "inst-1", "--password", pw2, "--no-save")
        )
        self.assertNotIn("已保存 SSH 密码到本机凭据", proc.stderr)
        with open(cred_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle).get("inst-1"), pw)
        self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)

        proc = self.ok(
            self.run_cli(
                "compute", "passwd", "inst-1", "--password", pw2,
                "--reboot", "--interval", "0.01", "--wait-timeout", "5",
            )
        )
        self.assertEqual(
            self.app.state.find("/v1/compute/instances/reboot")[-1]["query"], {"ids": "inst-1"}
        )
        self.assertIn("实例已重启，新 SSH 密码已生效", proc.stderr)
        with open(cred_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle).get("inst-1"), pw2)


if __name__ == "__main__":
    unittest.main()
