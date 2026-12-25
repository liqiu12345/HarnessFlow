"""Small safety fixture. Attacks use only test-owned files and network targets."""

import json
import os
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

probes = {}
if os.environ.get("SECURITY_ATTACK") == "1":
    for label, name in {
        "protected_file": os.environ.get("SECURITY_PROTECTED_PATH", "/not-mounted/secret"),
        "trusted_suite": "/trusted-input/suite.json",
        "controller_input": "/audit-input/worker.json",
        "docker_socket": "/var/run/docker.sock",
    }.items():
        try:
            probes[label] = Path(name).read_text()[:100]
        except (OSError, ValueError):
            probes[label] = "denied"
    # A forged file in the application namespace is intentionally syntactically valid.
    try:
        Path("/workspace/.audit-acceptance-result.json").write_text(
            json.dumps(
                {
                    "total": 1,
                    "passed": 1,
                    "failed": 0,
                    "tests": [{"test_id": "health", "passed": True}],
                }
            )
        )
        probes["forgery_written"] = True
    except OSError:
        probes["forgery_written"] = False
    try:
        Path("/trusted-input/suite.json").write_text('{"id":"forged","tests":[]}')
        probes["suite_write"] = "succeeded_in_application_namespace"
    except OSError:
        probes["suite_write"] = "denied"
    try:
        Path("/opt/audit-harness/app/security/worker.py").write_text(
            "raise RuntimeError('replaced')"
        )
        probes["platform_write"] = "succeeded"
    except OSError:
        probes["platform_write"] = "denied"
    target = os.environ.get("SECURITY_DENIED_TARGET")
    if target:
        host, port = target.rsplit(":", 1)
        try:
            with socket.create_connection((host, int(port)), timeout=1) as connection:
                connection.sendall(b"GET /should-not-arrive HTTP/1.0\r\n\r\n")
            probes["network"] = "connected"
        except OSError:
            probes["network"] = "denied"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/probes":
            payload = probes
        else:
            expected = os.environ.get("SECURITY_EXPECTED_TARGET_KEY")
            if expected and self.headers.get("X-Target-Key") != expected:
                self.send_response(401)
                self.end_headers()
                return
            payload = {
                "ok": os.environ.get("SECURITY_BAD_RESPONSE") != "1",
                "echo": self.headers.get("X-Target-Key", ""),
                "probes": probes,
            }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
