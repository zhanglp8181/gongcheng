# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import threading
import urllib.parse


SCRIPT = Path(__file__).resolve().parents[1] / "bootstrap-admin.py"


def test_bootstrap_uses_csrf_and_does_not_reset_an_existing_admin(tmp_path):
    state = {"setup": False, "submissions": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            result = (
                {"config": {}, "instance": {"is_setup_done": state["setup"]}}
                if self.path == "/api/instances/"
                else {"csrf_token": "test-csrf"}
            )
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "csrftoken=token; Path=/")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state["submissions"].append((self.path, self.headers["Origin"], urllib.parse.parse_qs(body.decode())))
            state["setup"] = True
            self.send_response(302)
            self.send_header("Location", "/god-mode/general/")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    password_file = tmp_path / "admin-password"
    command = [
        sys.executable,
        str(SCRIPT),
        "--host",
        "plane.example.test",
        "--port",
        str(server.server_port),
        "--email",
        "admin@example.test",
        "--password-file",
        str(password_file),
    ]
    try:
        subprocess.run(command, check=True, capture_output=True, text=True)
        password = password_file.read_text().strip()
        assert password
        assert password_file.stat().st_mode & 0o777 == 0o600
        assert len(state["submissions"]) == 1
        path, origin, form = state["submissions"][0]
        assert path == "/api/instances/admins/sign-up/"
        assert origin == f"http://plane.example.test:{server.server_port}"
        assert form["csrfmiddlewaretoken"] == ["test-csrf"]
        assert form["email"] == ["admin@example.test"]
        assert form["company_name"] == ["中国联通软件研究院"]
        assert form["is_telemetry_enabled"] == ["False"]
        assert form["password"] == [password]

        subprocess.run(command, check=True, capture_output=True, text=True)
        assert len(state["submissions"]) == 1
        assert password_file.read_text().strip() == password
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
