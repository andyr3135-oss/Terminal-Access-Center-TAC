"""What the progress screens say while the TAC server itself does not answer.

python -m tests.check_disconnect [--out DIR]
No SSH: a temporary data dir holds one 'running' transfer row, and the
terminal page runs a local shell command. The server is really stopped and started
again on the same port, first as the same run, then as a new run whose old
login no longer counts.
"""
import argparse
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from tac.web.app import create_app

SIZES = [(1920, 1080), (1440, 900), (1280, 720), (390, 844)]
LOST = "TAC 서버에 연결하지 못했습니다"
ENDED = "로그인이 끝났습니다"


class Server:
    def __init__(self, app, port=0):
        self.srv = make_server("127.0.0.1", port, app, threaded=True)
        self.port = self.srv.server_port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("artifacts/disconnect"))
    out = ap.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="tac-disconnect-"))
    config = {"DATA_DIR": root / "data", "HOME": root, "TERMINAL": False}
    token = secrets.token_urlsafe(16)
    app = create_app({**config, "LAUNCH_TOKEN": token})
    ext = app.extensions["tac"]
    store, terms = ext["store"], ext["terms"]
    hid = store.add_host(name="demo", host="192.0.2.10", port=22, user="ops")
    tid = store.add_transfer(host_id=hid, direction="upload", local=str(root / "sample.bin"),
                             remote="sample.bin", size=1000000)
    store.update_transfer(tid, state="verifying", done=400000)
    one = Server(app)
    base = f"http://127.0.0.1:{one.port}"
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            p = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
            reads = []
            p.on("request", lambda r: reads.append(time.monotonic()) if "/read?" in r.url else None)
            p.goto(f"{base}/enter/{token}")
            page = f"{base}/transfers/{tid}"
            note = p.locator("[data-lost]")
            p.goto(page)
            expect(p.locator("[data-pct]")).to_contain_text("40%")
            p.wait_for_timeout(2500)
            expect(note).to_be_hidden()

            # 1) the server stops: say so, keep the last figures and their time
            one.stop()
            expect(note).to_contain_text(LOST, timeout=8000)
            expect(note).to_contain_text("마지막 확인")
            expect(p.locator("[data-pct]")).to_contain_text("40%")
            for theme in ("light", "dark"):
                p.evaluate(f"document.documentElement.dataset.theme='{theme}'")
                for w, h in SIZES:
                    p.set_viewport_size({"width": w, "height": h})
                    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (w, theme)
                    p.screenshot(path=out / f"lost-{theme}-{w}x{h}.png")

            # 2) the same run answers again: the notice goes away by itself
            one = Server(app, one.port)
            expect(note).to_be_hidden(timeout=8000)

            # 3) an answer that never comes counts as lost too
            p.add_init_script("const w = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = (ms) => w(ms / 60);")
            held = []
            p.goto(page)
            p.route("**/status", lambda r: held.append(r))
            expect(note).to_contain_text(LOST, timeout=8000)
            p.unroute("**/status")
            expect(note).to_be_hidden(timeout=8000)

            # 3b) TAC answers but could not read the remote size: not 0 percent
            p.route("**/status", lambda r: r.fulfill(json={"state": "running", "label": "전송 중", "done": None,
                                                          "size": 1000000, "running": True, "speed": None, "left": None}))
            expect(note).to_contain_text("읽지 못했습니다", timeout=8000)
            expect(p.locator("[data-pct]")).to_contain_text("40%")
            assert p.locator("[data-bar]").evaluate("e => e.value") == 400000
            p.unroute("**/status")
            expect(note).to_be_hidden(timeout=8000)

            # 4) the transfer list on a host's file page (only its script part)
            p.goto(page)
            fragment = f"""<section data-active='/transfers/active'><p data-lost hidden></p><ul><li data-tid='{tid}'>
                <small data-line></small><span data-badge></span><progress data-bar></progress></li></ul></section>"""
            p.route("**/transfers", lambda r: r.fulfill(content_type="text/html", body=(
                "<!doctype html><body>" + fragment + "<script src='/static/tac.js'></script>")))
            p.goto(f"{base}/transfers")
            expect(p.locator("[data-line]")).to_contain_text("390.6 KiB")
            p.route("**/transfers/active", lambda r: r.abort())
            expect(p.locator("[data-lost]")).to_contain_text(LOST, timeout=8000)
            p.unroute("**/transfers/active")
            p.unroute("**/transfers")

            # 5) a new run: the old login is over, polling again cannot help
            p.goto(page)
            p.wait_for_timeout(1200)
            t = p.context.new_page()
            t.on("request", lambda r: reads.append(time.monotonic()) if "/read?" in r.url else None)
            t.goto(page)
            owner = p.context.request  # same cookies
            sid = open_terminal(app, terms, owner, base)
            t.goto(f"{base}/term/{sid}?hid={hid}")
            expect(t.locator("[data-term-state]")).to_have_text("연결됨", timeout=8000)
            one.stop()
            expect(t.locator("[data-term-state]")).to_have_text("재연결 중", timeout=30000)
            fresh = create_app({**config, "DATA_DIR": root / "data2", "LAUNCH_TOKEN": "other"})
            one = Server(fresh, one.port)
            expect(note).to_contain_text(ENDED, timeout=8000)
            p.set_viewport_size({"width": 1440, "height": 900})
            p.screenshot(path=out / "ended.png")
            t.wait_for_timeout(1500)
            before = len(reads)
            t.wait_for_timeout(1500)
            print("terminal: reads in 1.5 s after the login ended:", len(reads) - before,
                  "· state:", t.locator("[data-term-state]").text_content())
            t.screenshot(path=out / "terminal-ended.png")
            expect(t.locator("[data-term-end]")).to_contain_text(ENDED)
            assert len(reads) - before == 0, "the terminal keeps asking"
            for r in held:
                try:
                    r.abort()
                except Exception:
                    pass
            b.close()
    finally:
        one.stop()
        terms.close_all()
        shutil.rmtree(root, ignore_errors=True)
    print("TAC disconnect check passed")


def open_terminal(app, terms, client, base):
    """A pty session owned by this browser: the owner is read from its cookie."""
    from flask.sessions import SecureCookieSessionInterface
    cookie = next(c["value"] for c in client.storage_state()["cookies"] if c["name"] == app.config["SESSION_COOKIE_NAME"])
    data = SecureCookieSessionInterface().get_signing_serializer(app).loads(cookie)
    return terms.open(["sh", "-c", "echo ready; exec cat"], data["csrf"], "ops@demo").id


if __name__ == "__main__":
    main()
