"""HTTP 客户端：JSON / multipart / SSE 流式 / 文件下载 / 错误解析。全部基于标准库。"""
from __future__ import annotations

import http.client
import json
import os
import socket
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Iterable, Iterator, Optional

from . import __version__
from .errors import CliError


class ApiError(CliError):
    def __init__(self, message: str, status: Optional[int] = None, body: Optional[bytes] = None):
        super().__init__(message)
        self.status = status
        self.body = body


class Response:
    def __init__(self, data: bytes, headers, status: int = 200):
        self.data = data
        self.headers = headers
        self.status = status

    @property
    def content_type(self) -> str:
        return (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()

    def text(self) -> str:
        return self.data.decode("utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.text())
        except ValueError:
            raise ApiError(
                f"接口返回的不是合法 JSON：{_short(self.text())}", status=self.status
            ) from None


def _short(text: str, limit: int = 300) -> str:
    text = (text or "").strip().replace("\r", " ").replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def extract_error_message(raw: bytes, status: int) -> str:
    """兼容 {"error":{"message":...}}、{"error":"..."}、{"error":401,"message":"..."} 等格式。"""
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    message = None
    try:
        obj = json.loads(text)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        err = obj.get("error")
        if isinstance(err, dict):
            for key in ("message", "msg", "code", "type"):
                if err.get(key):
                    message = err[key]
                    break
            if not message:
                message = json.dumps(err, ensure_ascii=False)
        elif isinstance(err, str) and err.strip():
            message = err
        if not message:
            for key in ("message", "msg", "detail", "error_msg"):
                value = obj.get(key)
                if value:
                    message = (
                        value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    )
                    break
    if not message:
        message = _short(text) or f"HTTP {status}"
    return f"HTTP {status}: {message}"


def _encode_multipart(fields: dict, files: list):
    boundary = "----moark" + uuid.uuid4().hex
    chunks = []
    for key, value in (fields or {}).items():
        if value is None:
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8")
        )
        chunks.append(str(value).encode("utf-8") + b"\r\n")
    for field, filename, data, ctype in files or []:
        filename = (filename or "blob").replace('"', "%22").replace("\r", "").replace("\n", "")
        ctype = ctype or "application/octet-stream"
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode(
                "utf-8"
            )
        )
        chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
        if isinstance(data, str):
            data = data.encode("utf-8")
        chunks.append(bytes(data) + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨主机重定向时移除 Authorization，避免把访问令牌转发给第三方。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            old = urllib.parse.urlparse(req.full_url)
            nxt = urllib.parse.urlparse(newurl)
            if (old.scheme.lower(), old.netloc.lower()) != (
                nxt.scheme.lower(),
                nxt.netloc.lower(),
            ):
                new.remove_header("Authorization")
        return new


class Client:
    def __init__(self, base_url: str, api_key: Optional[str] = None, timeout: float = 180.0):
        self.base_url = (base_url or "https://api.moark.com/v1").rstrip("/")
        self.api_key = api_key or None
        self.timeout = float(timeout)
        parsed = urllib.parse.urlparse(self.base_url)
        self._api_origin = (parsed.scheme.lower(), parsed.netloc.lower())
        self._opener = urllib.request.build_opener(_SafeRedirectHandler())

    def _build_url(self, path: str, query=None) -> str:
        if path.startswith(("http://", "https://")):
            url = path
        else:
            url = self.base_url + "/" + path.lstrip("/") if path else self.base_url
        if query:
            if isinstance(query, dict):
                pairs = [(k, v) for k, v in query.items() if v is not None]
            else:
                pairs = list(query)
            pairs = [(k, v) for k, v in pairs if v is not None]
            if pairs:
                sep = "&" if urllib.parse.urlparse(url).query else "?"
                url += sep + urllib.parse.urlencode(pairs, doseq=True)
        return url

    def _auth_header_for(self, url: str) -> Optional[str]:
        if not self.api_key:
            return None
        parsed = urllib.parse.urlparse(url)
        # 不把访问令牌发送给第三方主机
        if (parsed.scheme.lower(), parsed.netloc.lower()) != self._api_origin:
            return None
        return f"Bearer {self.api_key}"

    def _open(
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        form=None,
        files=None,
        query=None,
        headers=None,
        timeout=None,
    ):
        url = self._build_url(path, query)
        method = method.upper()
        hdrs = {
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": f"moark-cli/{__version__}",
        }
        auth = self._auth_header_for(url)
        if auth:
            hdrs["Authorization"] = auth
        data = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif files is not None:
            data, ctype = _encode_multipart(form or {}, files)
            hdrs["Content-Type"] = ctype
        elif form is not None:
            data = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        for key, value in (headers or {}).items():
            hdrs[key] = value
        try:
            request = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        except ValueError as exc:
            raise ApiError(f"无效的请求地址或请求头：{exc}") from None
        effective_timeout = self.timeout if timeout is None else float(timeout)
        try:
            resp = self._opener.open(request, timeout=effective_timeout)
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                pass
            raise ApiError(
                extract_error_message(raw, exc.code), status=exc.code, body=raw
            ) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)) or "timed out" in str(reason):
                raise ApiError(f"请求超时（{effective_timeout:g}s）：{url}") from None
            raise ApiError(f"网络请求失败：{reason}（{url}）") from None
        except (socket.timeout, TimeoutError):
            raise ApiError(f"请求超时（{effective_timeout:g}s）：{url}") from None
        except http.client.HTTPException as exc:
            raise ApiError(
                f"网络请求失败：{exc.__class__.__name__}: {exc}（{url}）"
            ) from None
        except (OSError, ValueError) as exc:
            raise ApiError(f"网络请求失败：{exc}（{url}）") from None
        return resp, url

    def request(self, method: str, path: str, *, timeout=None, **kwargs) -> Response:
        resp, _ = self._open(method, path, timeout=timeout, **kwargs)
        try:
            raw = resp.read()
            status = getattr(resp, "status", 200)
            headers = resp.headers
        except (socket.timeout, TimeoutError):
            raise ApiError("读取响应超时") from None
        except http.client.HTTPException as exc:
            raise ApiError(
                f"读取响应失败：{exc.__class__.__name__}: {exc}"
            ) from None
        except OSError as exc:
            raise ApiError(f"读取响应失败：{exc}") from None
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return Response(raw, headers, status)

    def iter_sse(self, path: str, json_body=None, *, headers=None, timeout=None) -> Iterator[Any]:
        resp, url = self._open("POST", path, json_body=json_body, headers=headers, timeout=timeout)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        try:
            if "event-stream" not in ctype:
                # 有些情况下服务端会直接返回普通 JSON
                try:
                    raw = resp.read()
                except (socket.timeout, TimeoutError):
                    raise ApiError("读取响应超时") from None
                except http.client.HTTPException as exc:
                    raise ApiError(f"读取响应失败：{exc.__class__.__name__}: {exc}") from None
                except OSError as exc:
                    raise ApiError(f"读取响应失败：{exc}") from None
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    raise ApiError(f"无法解析响应：{_short(raw.decode('utf-8', 'replace'))}")
                if isinstance(obj, dict) and obj.get("error") and not obj.get("choices"):
                    raise ApiError(
                        "流式请求失败：" + extract_error_message(raw, getattr(resp, "status", 200)),
                        status=getattr(resp, "status", None),
                        body=raw,
                    )
                yield obj
                return
            data_lines = []

            def parse_event(lines):
                payload = "\n".join(lines).strip()
                if not payload:
                    return None
                if payload == "[DONE]":
                    return "[DONE]"
                try:
                    return json.loads(payload)
                except ValueError:
                    return payload

            def consume(parsed):
                """返回 (done, value)。value 为待 yield 的事件。"""
                if parsed is None:
                    return False, None
                if parsed == "[DONE]":
                    return True, None
                if isinstance(parsed, str):
                    if parsed.lstrip().startswith(("{", "[")):
                        raise ApiError(f"无法解析流式事件：{_short(parsed)}")
                    return False, None
                return False, parsed

            while True:
                try:
                    raw_line = resp.readline()
                except (socket.timeout, TimeoutError):
                    raise ApiError("读取流式响应超时") from None
                except http.client.HTTPException as exc:
                    raise ApiError(
                        f"读取流式响应失败：{exc.__class__.__name__}: {exc}"
                    ) from None
                except OSError as exc:
                    raise ApiError(f"读取流式响应失败：{exc}") from None
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                if not line.strip():
                    if data_lines:
                        parsed = parse_event(data_lines)
                        data_lines = []
                        done, value = consume(parsed)
                        if done:
                            return
                        if value is not None:
                            yield value
                    continue
                if line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if data_lines:
                    # 兼容省略空行分隔的服务端：已累积的内容能独立解析时先产出
                    existing = parse_event(data_lines)
                    if existing == "[DONE]":
                        return
                    if not isinstance(existing, str) or not existing.lstrip().startswith(("{", "[")):
                        data_lines = []
                        done, value = consume(existing)
                        if value is not None:
                            yield value
                data_lines.append(payload)
            if data_lines:
                parsed = parse_event(data_lines)
                data_lines = []
                done, value = consume(parsed)
                if done:
                    return
                if value is not None:
                    yield value
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def download(self, url: str, *, timeout=None):
        """下载结果文件。令牌只发给 API 主机，第三方存储链接不带 Authorization。"""
        # 仅对 API 主机附带令牌，避免把令牌泄露给结果 CDN
        headers = {"User-Agent": f"moark-cli/{__version__}"}
        parsed = urllib.parse.urlparse(url)
        if self.api_key and (parsed.scheme.lower(), parsed.netloc.lower()) == self._api_origin:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            request = urllib.request.Request(url, headers=headers, method="GET")
        except ValueError as exc:
            raise ApiError(f"无效的下载地址：{exc}") from None
        effective_timeout = max(self.timeout, 300.0) if timeout is None else float(timeout)
        try:
            resp = self._opener.open(request, timeout=effective_timeout)
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except Exception:
                pass
            raise ApiError(
                "下载失败：" + extract_error_message(raw, exc.code), status=exc.code
            ) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(f"下载失败：{reason}（{url}）") from None
        except (socket.timeout, TimeoutError):
            raise ApiError(f"下载超时（{effective_timeout:g}s）：{url}") from None
        except http.client.HTTPException as exc:
            raise ApiError(
                f"下载失败：{exc.__class__.__name__}: {exc}（{url}）"
            ) from None
        except (OSError, ValueError) as exc:
            raise ApiError(f"下载失败：{exc}（{url}）") from None
        try:
            data = resp.read()
            ctype = resp.headers.get("Content-Type")
        except (socket.timeout, TimeoutError):
            raise ApiError("下载超时") from None
        except http.client.HTTPException as exc:
            raise ApiError(f"下载失败：{exc.__class__.__name__}: {exc}") from None
        except OSError as exc:
            raise ApiError(f"下载失败：{exc}") from None
        finally:
            try:
                resp.close()
            except Exception:
                pass
        return data, ctype
