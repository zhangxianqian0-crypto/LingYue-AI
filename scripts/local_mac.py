"""Manage only the two loopback servers started by this copy of the app."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / ".runtime"
RUN.mkdir(exist_ok=True)
STATE = RUN / "servers.json"
BASE = "http://127.0.0.1:3737"
NODE = ROOT / ".local-tools/bin/node"
ENV = dict(
    os.environ,
    SFA_HOST="127.0.0.1",
    SFA_PORT="8737",
    SFA_CORS_ORIGINS=BASE,
    NEXT_TELEMETRY_DISABLED="1",
    PATH=str(NODE.parent) + ":" + os.environ.get("PATH", ""),
)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def identity(pid):
    return subprocess.run(
        ["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True
    ).stdout.strip()


def stop():
    if not STATE.is_file():
        return
    for pid, started in json.loads(STATE.read_text()):
        if started and identity(pid) == started:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    STATE.unlink(missing_ok=True)


def ready():
    try:
        with opener.open("http://127.0.0.1:8737/", timeout=2) as r:
            if json.load(r).get("service") != "灵跃 AI":
                return False
        with opener.open(BASE + "/api/scenarios", timeout=2) as r:
            return len(json.load(r)["scenarios"]) >= 5
    except (ValueError, KeyError, OSError):
        return False


def start():
    if STATE.is_file() and ready():
        return
    if STATE.is_file():
        stop()
        time.sleep(1)
    for port in (3737, 8737):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                sys.exit(f"本机端口 {port} 正在使用，请稍后重试。")
    children = []
    try:
        for folder, command in [
            ("backend", [".venv/bin/python", "api_server.py"]),
            (
                "frontend",
                [
                    str(NODE),
                    "node_modules/next/dist/bin/next",
                    "start",
                    "-H",
                    "127.0.0.1",
                    "-p",
                    "3737",
                ],
            ),
        ]:
            with (RUN / (folder + ".log")).open("w") as log:
                proc = subprocess.Popen(
                    command,
                    cwd=ROOT / folder,
                    env=ENV,
                    start_new_session=True,
                    stdout=log,
                    stderr=log,
                    stdin=subprocess.DEVNULL,
                )
            children.append(proc)
            STATE.write_text(json.dumps([(p.pid, identity(p.pid)) for p in children]))
        for _ in range(100):
            if ready():
                return
            if any(p.poll() is not None for p in children):
                break
            time.sleep(0.3)
        raise RuntimeError("启动失败，请检查工作台的本机日志。")
    except Exception:
        stop()
        raise


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["stop"]:
        stop()
    else:
        start()
        if "--no-browser" not in sys.argv:
            subprocess.run(["/usr/bin/open", BASE], check=True)
