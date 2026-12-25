"""外部 HTTP 桥接（M4，默认关闭，DESIGN §9.4）。

配置（G 组）：
- `external_api_enabled`（默认 false）
- `external_api_host`（默认 "127.0.0.1"）
- `external_api_port`（默认 0 = 不监听）
- `external_api_token`（默认 ""；非空时要求 `Authorization: Bearer <token>` 或 `X-Api-Token`）

端点（全部 JSON）：
- `GET  /health`                      → {ok, plugin, version}
- `GET  /state?umo=`                  → bridge.get_state
- `GET  /relation?umo=`               → bridge.get_relation
- `GET  /schedule`                    → bridge.get_schedule
- `GET  /memories?umo=&query=&top_k=` → bridge.get_memories
- `POST /remember` `{umo, content, ...}` → bridge.add_memory
- `POST /proactive/pause` `{umo, reason}` → bridge.proactive_pause
- `POST /proactive/resume` `{umo}`    → bridge.proactive_resume

`dispatch(method, path, query, body, token)` 是纯函数，便于单测；
`start()` 在后台线程启动 `ThreadingHTTPServer`，`stop()` 关闭。
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger("astrbot_plugin_humanoid_companion")

PLUGIN_NAME = "astrbot_plugin_humanoid_companion"
_VERSION = "1.0.0-beta.10"


def _q(query: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = query.get(key) or []
    return str(vals[0]) if vals else default


class ExternalApi:
    """可选的外部 HTTP API。"""

    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ── 配置 ──────────────────────────────────────────────────
    @property
    def config(self) -> Any:
        return getattr(self.plugin, "config", None)

    def _cfg(self, key: str, default: Any) -> Any:
        cfg = self.config
        if cfg is None:
            return default
        try:
            if isinstance(default, bool):
                return bool(cfg.get_bool(key, default))
            if isinstance(default, int):
                return int(cfg.get_int(key, default))
            return str(cfg.get_str(key) or default)
        except Exception:
            return default

    def enabled(self) -> bool:
        return bool(self._cfg("external_api_enabled", False))

    def host(self) -> str:
        return self._cfg("external_api_host", "127.0.0.1") or "127.0.0.1"

    def port(self) -> int:
        try:
            return int(self._cfg("external_api_port", 0) or 0)
        except Exception:
            return 0

    def token(self) -> str:
        return self._cfg("external_api_token", "") or ""

    def should_listen(self) -> bool:
        return self.enabled() and self.port() > 0

    # ── 纯函数分发 ────────────────────────────────────────────
    def _auth_ok(self, token_header: str = "") -> bool:
        expected = self.token()
        if not expected:
            return True
        got = str(token_header or "").strip()
        if got.lower().startswith("bearer "):
            got = got[7:].strip()
        return got == expected

    def dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]] | None = None,
        body: dict[str, Any] | None = None,
        token_header: str = "",
    ) -> tuple[int, dict[str, Any]]:
        """处理一次请求，返回 (status_code, payload)。"""
        if not self.enabled():
            return 403, {"ok": False, "error": "外部 API 未启用（external_api_enabled=false）"}
        if not self._auth_ok(token_header):
            return 401, {"ok": False, "error": "token 无效"}
        bridge = getattr(self.plugin, "bridge", None)
        if bridge is None:
            return 503, {"ok": False, "error": "桥接未就绪"}
        q = query or {}
        b = body if isinstance(body, dict) else {}
        p = urlparse(path).path.rstrip("/") or "/"
        m = str(method or "GET").upper()

        try:
            if m == "GET" and p == "/health":
                return 200, {"ok": True, "plugin": PLUGIN_NAME, "version": _VERSION}
            if m == "GET" and p == "/state":
                return 200, bridge.get_state(_q(q, "umo"))
            if m == "GET" and p == "/relation":
                return 200, bridge.get_relation(_q(q, "umo"))
            if m == "GET" and p == "/schedule":
                return 200, bridge.get_schedule(_q(q, "umo"))
            if m == "GET" and p == "/memories":
                return 200, bridge.get_memories(
                    _q(q, "umo"),
                    _q(q, "query"),
                    int(_q(q, "top_k", "5") or 5),
                )
            if m == "POST" and p == "/remember":
                return 200, bridge.add_memory(
                    str(b.get("umo") or ""),
                    str(b.get("content") or ""),
                    about=str(b.get("about") or "user"),
                    audience=str(b.get("audience") or ""),
                    sensitivity=str(b.get("sensitivity") or ""),
                    kind=str(b.get("kind") or "fact"),
                    idempotency_key=str(b.get("idempotency_key") or ""),
                )
            if m == "POST" and p == "/proactive/pause":
                return 200, bridge.proactive_pause(
                    str(b.get("umo") or ""), str(b.get("reason") or "")
                )
            if m == "POST" and p == "/proactive/resume":
                return 200, bridge.proactive_resume(str(b.get("umo") or ""))
        except Exception as exc:  # noqa: BLE001
            return 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return 404, {"ok": False, "error": f"未知路由：{m} {p}"}

    # ── 服务器生命周期 ────────────────────────────────────────
    def start(self) -> bool:
        """按配置启动监听；返回是否启动。"""
        if not self.should_listen():
            return False
        if self._server is not None:
            return True
        api = self

        class _Handler(BaseHTTPRequestHandler):
            server_version = "HumanoidCompanionBridge/1.0"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                logger.debug("external api: " + fmt, *args)

            def _handle(self, method: str) -> None:
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                body: dict[str, Any] = {}
                length = 0
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except Exception:
                    length = 0
                if length > 0 and length < 1024 * 1024:
                    try:
                        raw = self.rfile.read(length)
                        parsed_body = json.loads(raw.decode("utf-8") or "{}")
                        if isinstance(parsed_body, dict):
                            body = parsed_body
                    except Exception:
                        body = {}
                token = self.headers.get("Authorization") or self.headers.get("X-Api-Token") or ""
                status, payload = api.dispatch(method, self.path, query, body, token)
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except Exception:
                    pass

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        try:
            server = ThreadingHTTPServer((self.host(), self.port()), _Handler)
        except Exception as exc:
            logger.warning("外部 API 启动失败 %s:%s: %s", self.host(), self.port(), exc)
            return False
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, name="hc-external-api", daemon=True)
        thread.start()
        self._server = server
        self._thread = thread
        logger.info("外部 API 已启动：http://%s:%s", self.host(), self.port())
        return True

    def stop(self) -> None:
        server = self._server
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled(),
            "listening": self._server is not None,
            "host": self.host(),
            "port": self.port(),
            "token_required": bool(self.token()),
        }
