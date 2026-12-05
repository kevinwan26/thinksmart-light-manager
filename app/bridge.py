"""Opt-in local Android bridge. Run all controller actions on Tk's thread."""

from concurrent.futures import Future, TimeoutError
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Empty, Full, Queue
from secrets import token_urlsafe
from threading import Thread

ADDRESS = "127.0.0.1"
PORT = 18727
ACTIONS = {"refresh", "top", "ring", "both", "reset", "audio", "playback", "mic", "mixed", "meter", "sweep"}


class AndroidBridge:
    def __init__(self):
        self.token = token_urlsafe(24)
        self.requests = Queue(maxsize=12)
        bridge = self
        page = Path(__file__).with_name("android.html").read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def setup(self):
                super().setup()
                self.connection.settimeout(3)

            def reply(self, status, body, mime="application/json; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                 "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.handle_request("GET")

            def do_POST(self):
                self.handle_request("POST")

            def handle_request(self, method):
                if self.headers.get("Host") != f"{ADDRESS}:{PORT}":
                    self.reply(403, b"{}")
                    return
                if method == "GET" and self.path == "/":
                    self.reply(200, page, "text/html; charset=utf-8")
                    return
                header = self.headers.get("Authorization", "").encode("utf-8")
                if not hmac.compare_digest(header, f"Bearer {bridge.token}".encode("ascii")):
                    self.reply(401, b"{}")
                    return
                action = self.path.removeprefix("/api/")
                if method == "GET" and self.path == "/api/status":
                    action = None
                elif (method != "POST" or action not in ACTIONS or self.path != f"/api/{action}"
                      or self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding")):
                    self.reply(404, b"{}")
                    return
                response = Future()
                try:
                    bridge.requests.put_nowait((action, response))
                    payload = response.result(timeout=2)
                except (TimeoutError, Full):
                    response.cancel()
                    self.reply(503, b"{}")
                    return
                self.reply(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

        self.server = ThreadingHTTPServer((ADDRESS, PORT), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def drain(self, controller):
        for _ in range(12):
            try:
                action, response = self.requests.get_nowait()
            except Empty:
                return
            if response.set_running_or_notify_cancel():
                response.set_result(controller(action))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
