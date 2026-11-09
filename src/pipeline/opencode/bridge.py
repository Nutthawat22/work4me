"""Private HTTP control service and a minimal stdio MCP forwarder.

Only the generated coordinator policy can use these tools. Project code does
not select MCP commands, URLs, credentials or execution policy.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import urllib.error
import urllib.request

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pipeline.opencode.protocol import TOOL_DEFINITIONS, TOOLS, validate

MAX_FRAME = 256 * 1024


class ControlService:
    def __init__(self, dispatch):
        self.token = secrets.token_urlsafe(32)
        service = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(5)

            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.path != "/call" or not secrets.compare_digest(
                    self.headers.get("Authorization", ""), "Bearer " + service.token
                ):
                    self.send_error(403)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= MAX_FRAME:
                        raise ValueError("Control request exceeds its size limit")
                    payload = json.loads(self.rfile.read(size))
                    if not isinstance(payload, dict) or set(payload) != {"name", "arguments"}:
                        raise ValueError("Malformed control request")
                    name = payload["name"]
                    if not isinstance(name, str) or name not in TOOLS:
                        raise ValueError("Unknown coordinator operation")
                    validate(payload["arguments"], TOOLS[name]["inputSchema"])
                    value = {"ok": True, "result": dispatch(name, payload["arguments"])}
                except ValueError as error:
                    value = {"ok": False, "error": str(error)}
                except Exception:
                    # Detailed failures belong in the supervisor's private
                    # artifacts, never an arbitrary exception/credential echo.
                    value = {"ok": False, "error": "Coordinator operation failed; inspect run status"}
                encoded = json.dumps(value).encode()
                if len(encoded) > MAX_FRAME:
                    encoded = b'{"ok":false,"error":"Control result exceeds its size limit"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                try:
                    self.wfile.write(encoded)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = 1
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.05),
                                       name="work4me-control", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def config(self, timeout_s):
        return {
            "type": "local", "command": [sys.executable, str(Path(__file__).resolve())],
            "enabled": True, "timeout": timeout_s * 1000,
            "environment": {
                "WORK4ME_CONTROL_URL": f"http://127.0.0.1:{self.server.server_port}/call",
                "WORK4ME_CONTROL_TOKEN": self.token,
                "WORK4ME_CONTROL_TIMEOUT": str(timeout_s),
            },
        }

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def serve_stdio():
    url = os.environ["WORK4ME_CONTROL_URL"]
    token = os.environ["WORK4ME_CONTROL_TOKEN"]
    timeout = int(os.environ["WORK4ME_CONTROL_TIMEOUT"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    output_lock = threading.Lock()
    pending = threading.BoundedSemaphore(64)

    def handle(request):
        request_id = None
        try:
            request_id = request.get("id")
            if request_id is None:
                return
            method = request.get("method")
            if method == "initialize":
                result = {"protocolVersion": request.get("params", {}).get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "work4me-supervisor", "version": "1.0.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOL_DEFINITIONS}
            elif method == "tools/call":
                params = request.get("params", {})
                payload = {"name": params.get("name"), "arguments": params.get("arguments", {})}
                http_request = urllib.request.Request(
                    url, data=json.dumps(payload).encode(),
                    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with opener.open(http_request, timeout=timeout) as response:
                        encoded = response.read(MAX_FRAME + 1)
                        if len(encoded) > MAX_FRAME:
                            raise ValueError("Oversized control result")
                        answer = json.loads(encoded)
                    result = {"content": [{"type": "text", "text": json.dumps(
                        answer.get("result") if answer.get("ok") else {"error": answer.get("error")}
                    )}], "isError": not answer.get("ok", False)}
                except (OSError, ValueError, urllib.error.URLError):
                    result = {"content": [{"type": "text", "text": "Supervisor transport failed; do not replay ambiguous work"}],
                              "isError": True}
            else:
                raise ValueError("Unsupported MCP method")
            reply = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except (ValueError, AttributeError):
            reply = {"jsonrpc": "2.0", "id": request_id,
                     "error": {"code": -32602, "message": "Invalid MCP request"}}
        with output_lock:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()

    def concurrent(request):
        try:
            handle(request)
        finally:
            pending.release()

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-control") as workers:
        while True:
            line = sys.stdin.buffer.readline(MAX_FRAME + 1)
            if not line or len(line) > MAX_FRAME:
                return
            try:
                request = json.loads(line)
                if not isinstance(request, dict):
                    continue
            except ValueError:
                continue
            params = request.get("params")
            name = params.get("name", "") if isinstance(params, dict) else ""
            if request.get("method") == "tools/call" and name not in ("worker_report", "review_report", "coordinator_report"):
                if not pending.acquire(blocking=False):
                    with output_lock:
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request.get("id"),
                                                     "error": {"code": -32000, "message": "MCP operation queue full"}}) + "\n")
                        sys.stdout.flush()
                    continue
                workers.submit(concurrent, request)
            else:
                # Reports must pass while delegation is waiting on that very
                # worker. They cannot queue behind blocked coordinator calls.
                handle(request)


if __name__ == "__main__":
    serve_stdio()
