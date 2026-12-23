"""Live check on the isolated lab VM: TAC is killed in the middle of an upload
and started again. Reports what the open page says, whether the old sftp
process is still sending, and whether resuming ends with matching SHA-256.

python -m scripts.live_restart [--signal KILL|TERM]
"""
import argparse
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

KEY = Path.home() / ".local/share/lac-lab/vmkey"
SERVE = """
import sys
from pathlib import Path
from werkzeug.serving import make_server
from tac.web.app import create_app
data, token, port = sys.argv[1:]
app = create_app({"DATA_DIR": Path(data), "LAUNCH_TOKEN": token, "TERMINAL": False, "LIMIT_KBIT": 4000})
make_server("127.0.0.1", int(port), app, threaded=True).serve_forever()
"""


def start(data, token, port):
    proc = subprocess.Popen([sys.executable, "-c", SERVE, str(data), token, str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/static/tac.css", timeout=2).close()
            return proc
        except OSError:
            time.sleep(0.1)
    raise SystemExit("TAC did not start")


def senders(data):
    """sftp processes that belong to this run (its known_hosts path is unique)."""
    out = subprocess.run(["pgrep", "-af", "sftp"], capture_output=True, text=True).stdout
    return [line.split()[0] for line in out.splitlines() if str(data) in line and "pgrep" not in line]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--signal", default="KILL", choices=["KILL", "TERM"])
    how = getattr(signal, "SIG" + ap.parse_args().signal)
    root = Path(tempfile.mkdtemp(prefix="tac-restart-", dir=Path.home() / ".cache"))
    remote = f"/home/ubuntu/{root.name}.bin"
    data, src = root / "data", root / "big.bin"
    src.write_bytes(os.urandom(9 << 20))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    proc = start(data, "one", port)
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            p = b.new_context().new_page()
            p.set_default_timeout(60000)
            expect.set_options(timeout=60000)
            p.goto(f"{base}/enter/one")
            csrf = p.locator("input[name=csrf]").first.get_attribute("value")
            post = lambda path, **f: p.request.post(base + path, form={"csrf": csrf, **f})
            post("/connect", address="ubuntu@127.0.0.1:25438", key=str(KEY))
            post("/hosts/1/trust", confirm="yes")
            post("/hosts/1/transfers", direction="upload", local=str(src), remote=remote, overwrite="yes")
            p.goto(f"{base}/transfers/1")
            pct = lambda: int((re.match(r"\d+", p.locator("[data-pct]").text_content()) or [0])[0])
            while pct() < 15:
                p.wait_for_timeout(300)
            seen = pct()
            proc.send_signal(how)
            proc.wait(10)
            expect(p.locator("[data-lost]")).to_contain_text("PTAC 서버에 연결하지 못했습니다")
            print("killed at", seen, "% · page:", p.locator("[data-lost]").text_content())
            time.sleep(1)
            left = len(senders(data))
            print("page still shows", pct(), "% · sftp left behind:", left)
            proc = start(data, "two", port)
            expect(p.locator("[data-lost]")).to_contain_text("로그인이 끝났습니다")
            print("after restart · page:", p.locator("[data-lost]").text_content())
            p.goto(f"{base}/enter/two")
            p.goto(f"{base}/transfers/1")
            print("state:", p.locator("[data-state]").text_content().strip(), "·",
                  p.locator("[data-message]").text_content())
            p.get_by_role("button", name="이어 보내기").click()
            expect(p.locator(".steps li.done").last).to_contain_text("완료", timeout=180000)
            print("resumed:", p.locator(".okt").text_content())
            b.close()
            assert not left, "sftp outlived TAC"
    finally:
        proc.kill()
        for pid in senders(data):
            os.kill(int(pid), signal.SIGTERM)
        shutil.rmtree(root, ignore_errors=True)
        lab = KEY.parent
        subprocess.run(["ssh", "-F", "/dev/null", "-i", str(KEY), "-o", "BatchMode=yes", "-o",
                        f"UserKnownHostsFile={lab / 'known_hosts'}", "-p", "25438", "ubuntu@127.0.0.1",
                        "rm", "-f", "--", remote], timeout=60)


if __name__ == "__main__":
    main()
