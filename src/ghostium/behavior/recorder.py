"""Local recorder server: ``ghostium record`` opens the game in your normal browser."""

from __future__ import annotations

import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .dataset import DATA_DIR

PAGE = Path(__file__).with_name("recorder.html")


def run_recorder(data_dir: Path = DATA_DIR, *, open_browser: bool = True, port: int = 0) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    out = data_dir / f"session-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    done = threading.Event()
    lock = threading.Lock()
    stats = {"events": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/save":
                self.send_response(404)
                self.end_headers()
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            batch = json.loads(raw)
            with lock, out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(batch) + "\n")
                stats["events"] += len(batch.get("events", []))
            if batch.get("final"):
                done.set()
            self.send_response(204)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"recorder running at {url}  (saving to {out})")
    print("click 150 targets, then type 8 sentences (~10 min). Ctrl+C to stop early.")
    if open_browser:
        webbrowser.open(url)
    try:
        while not done.wait(1.0):
            pass
        time.sleep(1.0)
        print(f"session complete: {stats['events']} events saved")
    except KeyboardInterrupt:
        print(f"stopped: {stats['events']} events saved")
    finally:
        srv.shutdown()
