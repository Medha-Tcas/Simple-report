"""Dashboard on this PC only."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows this option would let a second copy of the collector start on the same port.
    allow_reuse_address = os.name != "nt"


def make_server(engine, port):
    class Handler(BaseHTTPRequestHandler):
        def allowed(self):
            # Refuse other web pages open in the same browser: they cannot send this Host or this header.
            own = {f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}"}
            if self.headers.get("Host") in own and (self.path == "/" or self.headers.get("X-Collector") == "1"):
                return True
            self.reply(403, {"error": "Not allowed"})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            if self.path == "/":
                self.reply(200, (HERE / "dashboard.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self.reply(200, engine.view())
            elif self.path == "/api/script":
                script = (HERE.parent / "apps-script" / "Code.gs").read_text(encoding="utf-8")
                self.reply(200, script.replace("PASTE_KEY_HERE", engine.config.sheet_key).encode(), "text/plain; charset=utf-8")
            else:
                self.reply(404, {"error": "Not found"})

        def do_POST(self):
            if not self.allowed():
                return
            try:
                data = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10000)) or b"{}")
                if self.path == "/api/sync":
                    engine.sync()
                elif self.path == "/api/pause":
                    if not engine.set_paused(data["machine"], bool(data["paused"])):
                        return self.reply(404, {"error": "No such machine"})
                else:
                    return self.reply(404, {"error": "Not found"})
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {"error": "Bad request"})
            self.reply(200, {"ok": True})

        def reply(self, status, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Server(("127.0.0.1", port), Handler)
