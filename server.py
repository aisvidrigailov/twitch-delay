#!/usr/bin/env python3
import json
import os
import re
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DATA_DIR", APP / "data"))
LIVE = DATA / "live"
FAVS = DATA / "favorites.json"
PORT = 8002
MAX_HOURS = float(os.environ.get("MAX_HOURS", "6"))
NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,25}$")

lock = threading.Lock()
state = {"channel": None, "procs": [], "started": 0.0}


def running():
    return bool(state["procs"]) and state["procs"][-1].poll() is None


def stop():
    for p in state["procs"]:
        if p.poll() is None:
            p.terminate()
    for p in state["procs"]:
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
    state["procs"] = []
    state["channel"] = None


def wipe():
    for f in LIVE.glob("seg_*.ts"):
        f.unlink()
    (LIVE / "index.m3u8").unlink(missing_ok=True)


def start(channel):
    stop()
    LIVE.mkdir(parents=True, exist_ok=True)
    wipe()

    sl = subprocess.Popen(
        ["streamlink", "-O", f"twitch.tv/{channel}", "audio_only"],
        stdout=subprocess.PIPE,
    )
    ff = subprocess.Popen(
        ["ffmpeg", "-loglevel", "warning", "-i", "-", "-c", "copy",
         "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "event",
         "-hls_segment_filename", "seg_%05d.ts", "index.m3u8"],
        stdin=sl.stdout, cwd=LIVE,
    )
    sl.stdout.close()
    state["procs"] = [sl, ff]
    state["channel"] = channel
    state["started"] = time.time()

    for _ in range(40):  # wait up to 20 s for the first segment
        if (LIVE / "index.m3u8").exists():
            return True
        if ff.poll() is not None:
            break
        time.sleep(0.5)
    stop()
    return False


def watchdog():
    # Safety net: stop and delete everything after MAX_HOURS of capture.
    while True:
        time.sleep(30)
        with lock:
            if running() and time.time() - state["started"] > MAX_HOURS * 3600:
                stop()
                wipe()


def load_favs():
    try:
        return json.loads(FAVS.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_favs(favs):
    FAVS.parent.mkdir(parents=True, exist_ok=True)
    FAVS.write_text(json.dumps(sorted(set(favs)), indent=2))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(LIVE), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args):
        pass

    def reply(self, obj, code=200):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            page = (APP / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
        elif self.path == "/api/status":
            self.reply({"running": running(), "channel": state["channel"]})
        elif self.path == "/api/favorites":
            self.reply(load_favs())
        else:
            super().do_GET()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self.reply({"ok": False, "error": "bad request"}, 400)
        channel = str(body.get("channel", "")).strip().lower()

        if self.path == "/api/stop":
            with lock:
                stop()
                wipe()
            return self.reply({"ok": True})

        if self.path in ("/api/start", "/api/favorites") and not NAME_RE.match(channel):
            return self.reply({"ok": False, "error": "Invalid channel name"}, 400)

        if self.path == "/api/start":
            with lock:
                ok = start(channel)
            return self.reply({
                "ok": ok,
                "error": None if ok else f"Could not capture {channel} (offline?)",
            })

        if self.path == "/api/favorites":
            with lock:
                favs = set(load_favs())
                if body.get("action") == "remove":
                    favs.discard(channel)
                else:
                    favs.add(channel)
                save_favs(favs)
            return self.reply(load_favs())

        self.reply({"ok": False, "error": "not found"}, 404)


if __name__ == "__main__":
    LIVE.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=watchdog, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop()
