"""给高级用户的本机端点（顶层 ADR 0014 修订，2026-10-19 定）：OpenAI 兼容，只听 127.0.0.1，带密钥，默认关。

让 pi 这类工具改 base_url 和 key 就能用主控的引擎，不再单独跑一个 oMLX（"体系里不应该有脱离主控的 LLM 运行实例"）。
- 模型：只有主控自己这一档的底座（配方里的名字）。不接受用户另外登记的模型（权重没按发布清单核过哈希）。
- 让路：请求算"用户在等"，排在后台前面，打字照旧最优先（打分是单独的进程）。
- 安全（ADR 0013 保留的）：只听本机；Host 只认 127.0.0.1 / localhost；网页发的（带 Origin，或 Sec-Fetch-Site 不是 none）一律拒绝；请求体有上限；
  请求文字不落盘、不进日志（日志只记模型、token 数、耗时、结束原因）。
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import secrets
import socket
import socketserver
import threading
from typing import Optional

from .engine import engine_package

DEFAULT_PORT = 17860            # 避开邮件助手页面的 8765、oMLX 的 8000、Ollama 的 11434、LM Studio 的 1234
PORT_TRIES = 20                 # 默认的被占了，往后找空的
KEYFILE = "endpoint-key"
PASS_FIELDS = ("messages", "max_tokens", "temperature", "top_p", "top_k", "stop", "seed", "presence_penalty", "frequency_penalty",
               "repetition_penalty", "response_format", "tools", "tool_choice", "parallel_tool_calls", "logprobs", "top_logprobs",
               "stream", "stream_options", "chat_template_kwargs", "min_p")


def port_free(port: int) -> bool:
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def pick_port(want: int) -> Optional[int]:
    for p in range(want, want + PORT_TRIES):
        if port_free(p):
            return p
    return None


# ---- 密钥 ------------------------------------------------------------------------------------------------

def _write_key(p: str, k: str) -> None:
    fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(k)
    os.replace(p + ".tmp", p)


def load_key(env_dir: str, rotate: bool = False) -> str:
    """端点的密钥。第一次用时生成一把；用户可以自己设（set_key，任意字符串，例如沿用自己 oMLX 那把，工具的配置就不用改），
    也可以设成空字符串：空就不校验密钥（10-19 定）。挡网页攻击的是 Host 校验和拒绝网页发的请求，那两道照旧。"""
    p = os.path.join(env_dir, KEYFILE)
    if not rotate:
        try:
            with open(p, encoding="utf-8") as f:
                return f.read().strip()       # 文件在就以它为准，空也算（= 不要密钥）
        except OSError:
            pass
    k = "lk-" + secrets.token_urlsafe(32)
    _write_key(p, k)
    return k


def set_key(env_dir: str, key: str) -> str:
    key = key.strip()
    if "\n" in key or "\r" in key or len(key) > 512:
        raise ValueError("密钥不能有换行，最长 512 个字符")
    _write_key(os.path.join(env_dir, KEYFILE), key)
    return key


# ---- HTTP ------------------------------------------------------------------------------------------------

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128     # 同主控的 socket：默认 5，几个程序同时连会被拒


def make_handler(hub, key_ref: dict):
    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "luoke-core"

        def log_message(self, fmt, *args):
            pass                             # 不记请求行（路径不含内容，但也没必要）；元数据由 hub.endpoint_chat 记

        def _json(self, code: int, obj: dict, close: bool = False) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def _err(self, code: int, kind: str, msg: str) -> None:
            # 出错一律关连接：被拒的请求体没读，HTTP/1.1 下剩下的字节会被当成下一个请求，
            # 网页把一个完整的请求写进请求体就能绕过 _guard（夹带的那个不带 Origin、Sec-Fetch-Site）
            self._json(code, {"error": {"type": kind, "message": msg}}, close=True)

        def _guard(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0].strip("[]")
            if host not in ("127.0.0.1", "localhost"):
                self._err(403, "forbidden", "只认 127.0.0.1 / localhost")       # 防 DNS rebinding
                return False
            # 网页发的一律拒绝：带 Origin 的（网页里的 fetch、表单）；不带 Origin 的跨站 GET（img、script）Host 照样是 127.0.0.1，
            # 浏览器给它们带 Sec-Fetch-Site（网页改不了这个头），密钥设成空时就只靠这一道挡。只看 Sec-Fetch-Site：
            # Node 的 fetch 也带 Sec-Fetch-Mode（pi 这类工具），不能拿它认浏览器；地址栏自己打开的是 "none"，放行
            if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site", "none") != "none":
                self._err(403, "forbidden", "不接受网页里发来的请求")
                return False
            auth = self.headers.get("Authorization") or ""
            if key_ref["key"] and not secrets.compare_digest(auth, "Bearer " + key_ref["key"]):     # 用户把密钥设成空：不校验
                self._err(401, "unauthorized", "密钥不对（在螺壳的设置 → 高级里复制）")
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            if self.path.rstrip("/") == "/v1/models":
                return self._json(200, {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "luoke-core"}
                                                                   for m in hub.endpoint_models()]})
            self._err(404, "not_found", "没有这个接口")

        def do_POST(self):
            if not self._guard():
                return
            if self.path.rstrip("/") != "/v1/chat/completions":
                return self._err(404, "not_found", "没有这个接口（现在只有 /v1/chat/completions 和 /v1/models）")
            n = int(self.headers.get("Content-Length") or 0)
            limit = engine_package(hub.recipe.engine["version"])["max_body"]     # 原样转给引擎：上限照引擎的，不让它读进来再被引擎拒
            if n <= 0:
                return self._err(400, "invalid_request", "请求体为空")
            if n > limit:
                return self._err(413, "too_large", f"请求体超过 {limit >> 20} MB")
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return self._err(400, "invalid_request", "不是 JSON")
            if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not isinstance(body.get("model"), str):
                return self._err(400, "invalid_request", "要有 model 和 messages")
            hub.endpoint_chat(self, body)

    return H


class Endpoint:
    """开、关、换端口。主控启动时按设置开；设置页改了就重开。"""

    def __init__(self, hub):
        self.hub = hub
        self.server: Optional[Server] = None
        self.port: Optional[int] = None
        self.key_ref = {"key": ""}

    def start(self, want_port: int) -> Optional[int]:
        self.stop()
        port = pick_port(want_port)
        if port is None:
            self.hub.log(f"endpoint: no free port from {want_port}")
            return None
        self.key_ref["key"] = load_key(self.hub.env_dir)
        self.server = Server(("127.0.0.1", port), make_handler(self.hub, self.key_ref))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = port
        self.hub.log(f"endpoint: listening on 127.0.0.1:{port}")
        return port

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.hub.log(f"endpoint: stopped (was 127.0.0.1:{self.port})")
        self.server = None
        self.port = None

    def set_key(self, key: str) -> str:
        self.key_ref["key"] = set_key(self.hub.env_dir, key)
        self.hub.log("endpoint: key set by the user" + ("" if self.key_ref["key"] else " (empty: no key check)"))
        return self.key_ref["key"]

    def rotate_key(self) -> str:
        self.key_ref["key"] = load_key(self.hub.env_dir, rotate=True)
        self.hub.log("endpoint: key rotated")
        return self.key_ref["key"]


def forward(engine, payload: dict, handler, stream: bool, cancel: threading.Event, timeout: float = 1800) -> dict:
    """把请求转给引擎，原样把答复交回去（流式就一行一行转）。返回 {"status", "usage", "error"}（只有元数据）。"""
    c = http.client.HTTPConnection("127.0.0.1", engine.port, timeout=timeout)
    info = {"status": None, "usage": None, "error": None}
    try:
        c.request("POST", "/v1/chat/completions", body=json.dumps(payload).encode("utf-8"), headers=engine.headers())
        r = c.getresponse()
        info["status"] = r.status
        if not stream or r.status != 200:
            data = r.read()
            if r.status == 200:
                try:
                    info["usage"] = json.loads(data).get("usage")
                except ValueError:
                    pass
            handler.send_response(r.status)
            handler.send_header("Content-Type", r.getheader("Content-Type") or "application/json")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            return info
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        while not cancel.is_set():
            line = r.readline()
            if not line:
                break
            if line.startswith(b"data: {") and b'"usage"' in line:
                try:
                    u = json.loads(line[6:]).get("usage")
                    info["usage"] = u or info["usage"]
                except ValueError:
                    pass
            try:
                handler.wfile.write(line)
                handler.wfile.flush()
            except OSError:
                info["error"] = "client_gone"
                break
        if cancel.is_set():
            info["error"] = "interrupted"
    except (OSError, http.client.HTTPException) as e:
        info["error"] = type(e).__name__
    finally:
        c.close()
    return info
