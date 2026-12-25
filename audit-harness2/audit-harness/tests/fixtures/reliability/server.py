"""One controlled service: response, startup delay and request delay are fixture parameters."""

import json
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

config = json.loads(Path("fixture.json").read_text())
time.sleep(config.get("startup_delay", 0))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(config.get("response_delay", 0))
        content = json.dumps({"ok": config.get("ok", True)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
