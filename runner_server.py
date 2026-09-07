#!/usr/bin/env python3
"""Private HTTP runner for the deterministic WantedSpace sync worker."""
import json
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPT = ROOT / "scripts" / "sync.py"

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}\n')
            return
        self.send_error(404)

    def do_POST(self):
        if self.path != "/run":
            self.send_error(404)
            return
        try:
            result = subprocess.run(
                ["python3", str(SCRIPT), "run"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=240,
                check=False,
            )
            body = {
                "status": "success" if result.returncode == 0 else "error",
                "exit_code": result.returncode,
                "result": json.loads(result.stdout) if result.stdout.strip() else None,
                "error": result.stderr.strip() or None,
            }
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n"
            self.send_response(200 if result.returncode == 0 else 500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception as exc:
            payload = json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False).encode("utf-8") + b"\n"
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8787), Handler).serve_forever()
