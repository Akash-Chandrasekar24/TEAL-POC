"""The bridge between the Fusion MCP server (our Python) and the TealCam add-in (inside Fusion). Standard library only: it runs in
Fusion's embedded Python too.

The add-in listens on 127.0.0.1 (a free port) and writes <inbox>/.bridge.json = {port, token, pid}; the MCP server reads it and sends
one JSON line per call: {"token", "tool", "args"} -> one JSON line back: the tool's result, or {"error": ...}. Only this machine can
connect, and only with the token (a fresh one each time Fusion starts the add-in), so no other program can drive Fusion through it.
"""
import json
import os
import secrets
import socket
import socketserver
import threading
from pathlib import Path

FILE = ".bridge.json"
TIMEOUT_S = 600.0                                                           # toolpath generation can take minutes


def serve(dispatch, inbox: Path, host: str = "127.0.0.1"):
    """Start listening; dispatch(tool, args) -> dict runs each call (the add-in hands it to Fusion's main thread). Returns the server
    (call .shutdown() to stop) after writing the connection file."""
    token = secrets.token_hex(16)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            for line in self.rfile:
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict) or not secrets.compare_digest(str(req.get("token", "")), token):
                        out = {"error": "refused: wrong or missing token"}
                    else:
                        out = dispatch(str(req.get("tool", "")), req.get("args") if isinstance(req.get("args"), dict) else {})
                except Exception as ex:                                     # a broken request never stops the bridge
                    out = {"error": f"{type(ex).__name__}: {ex}"}
                self.wfile.write((json.dumps(out, default=str) + "\n").encode("utf-8"))
                self.wfile.flush()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = Server((host, 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / FILE).write_text(json.dumps({"port": srv.server_address[1], "token": token, "pid": os.getpid()}), encoding="utf-8")
    return srv


def call(tool: str, args: dict, inbox: Path, timeout: float = TIMEOUT_S) -> dict:
    """One tool call to Fusion. Raises RuntimeError when Fusion (the TealCam add-in) is not running or the tool reports an error."""
    f = inbox / FILE
    if not f.is_file():
        raise RuntimeError("Fusion is not connected: start Fusion with the TealCam add-in running")
    info = json.loads(f.read_text(encoding="utf-8"))
    try:
        with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=timeout) as s:
            s.sendall((json.dumps({"token": info["token"], "tool": tool, "args": args or {}}) + "\n").encode("utf-8"))
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError as ex:
        raise RuntimeError(f"Fusion is not reachable ({ex}): is Fusion open with the TealCam add-in running?") from ex
    out = json.loads(buf or b"{}")
    if isinstance(out, dict) and out.get("error"):
        raise RuntimeError(out["error"])
    return out
