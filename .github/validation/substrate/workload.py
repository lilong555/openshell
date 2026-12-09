# SPDX-License-Identifier: Apache-2.0
"""Small in-memory witness for isolated suspend/restore experiments."""

import argparse
import json
from pathlib import Path
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


def serve(host: str, port: int) -> None:
    lock = threading.Lock()
    stop = threading.Event()
    state = {"marker": None, "ticks": 0}

    def advance() -> None:
        while not stop.wait(0.1):
            with lock:
                state["ticks"] += 1

    class Handler(BaseHTTPRequestHandler):
        def send_state(self) -> None:
            with lock:
                snapshot = dict(state)
            disk = Path('/opt/openshell-retention-marker')
            snapshot['file_marker'] = disk.read_text() if disk.exists() else None
            body = json.dumps(snapshot).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/qualify":
                result = subprocess.run(
                    ["/usr/local/bin/openshell-sandbox", "capability-probe-launch", "1000", "1000"],
                    capture_output=True, text=True, timeout=60,
                )
                body = json.dumps({"exit_code": result.returncode, "stdout": result.stdout,
                                   "stderr": result.stderr}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path != "/state":
                self.send_error(404)
                return
            self.send_state()

        def do_POST(self) -> None:
            if self.path != "/arm":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 1024:
                    raise ValueError("invalid body size")
                body = json.loads(self.rfile.read(size))
                marker = body.get("marker") if isinstance(body, dict) else None
                if not isinstance(marker, str) or not 1 <= len(marker) <= 128:
                    raise ValueError("marker must be a short string")
            except (ValueError, UnicodeError):
                self.send_error(400)
                return
            with lock:
                state["marker"] = marker
                state["ticks"] = 0
            Path('/opt/openshell-retention-marker').write_text(marker)
            self.send_state()

        def log_message(self, *_args: object) -> None:
            pass

    with HTTPServer((host, port), Handler) as server:
        server.timeout = 2
        ticker = threading.Thread(target=advance, daemon=True)
        ticker.start()
        print(json.dumps({"host": host, "port": server.server_port}), flush=True)
        try:
            server.serve_forever()
        finally:
            stop.set()
            ticker.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    serve(args.host, args.port)
