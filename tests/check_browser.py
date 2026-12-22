"""Browser check against a real SSH target (the isolated LAC lab VM by default).

python -m tests.check_browser [--out DIR]
Env: TAC_LIVE_HOST/PORT/USER/KEY override the target. Uses a temporary data
dir and a test file inside home; on the target only ~/tac-browser-sample.bin
is written.
"""
import argparse
import os
import secrets
import shutil
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from tac.web.app import create_app

SIZES = [(1920, 1080), (1440, 900), (1280, 720), (390, 844)]
HOST = os.environ.get("TAC_LIVE_HOST", "127.0.0.1")
PORT = os.environ.get("TAC_LIVE_PORT", "25438")
USER = os.environ.get("TAC_LIVE_USER", "ubuntu")
KEY = os.environ.get("TAC_LIVE_KEY", "~/.local/share/lac-lab/vmkey")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("artifacts/screens"))
    args = ap.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    # A throwaway home keeps the account name out of screenshots and paths.
    root = Path(tempfile.mkdtemp(prefix="tac-demo-"))
    home, data = root / "home", root / "home/.local/state/tac"
    (home / ".ssh").mkdir(parents=True)
    key = home / ".ssh/lab_ed25519"
    shutil.copyfile(os.path.expanduser(KEY), key)
    os.chmod(key, 0o600)
    sample_dir = home / "Documents"
    sample_dir.mkdir()
    sample = sample_dir / "sample.bin"
    sample.write_bytes(os.urandom(24 * 1024 * 1024))
    token = secrets.token_urlsafe(16)
    app = create_app({"DATA_DIR": data, "HOME": home, "LAUNCH_TOKEN": token, "TERMINAL": False, "LIMIT_KBIT": 6000})
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    errors = []
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 900})
            p = ctx.new_page()
            p.set_default_timeout(90000)
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            p.goto(base)
            expect(p.get_by_role("heading", name="실행 토큰이 필요합니다")).to_be_visible()
            p.goto(f"{base}/enter/{token}")
            errors.clear()  # the locked page above answers 401 on purpose
            p.evaluate("localStorage.setItem('tac-theme','light')")
            p.reload()
            expect(p.get_by_role("heading", name="접속 대상", exact=True)).to_be_visible()
            p.screenshot(path=out / "empty.png")

            def add(name, port):
                p.get_by_role("link", name="대상 등록").first.click()
                p.fill("input[name=name]", name)
                p.fill("input[name=host]", HOST)
                p.fill("input[name=port]", port)
                p.fill("input[name=user]", USER)
                p.fill("input[name=key]", str(key))
                p.get_by_role("button", name="등록하고 다음 단계로").click()
                expect(p.locator(".flash.ok")).to_contain_text("호스트 키 확인")

            # 1) register → host key (confirmation required) → check
            add("시험 VM", PORT)
            expect(p.get_by_role("button", name="접속 점검")).to_be_disabled()
            p.get_by_role("button", name="호스트 키 조회").click()
            expect(p.locator(".fp").first).to_contain_text("SHA256:")
            p.screenshot(path=out / "hostkey.png")
            p.get_by_role("button", name="이 키를 신뢰하고 등록").click()   # blocked: box unchecked
            expect(p.locator("input[name=confirm]")).to_be_visible()
            p.check("input[name=confirm]")
            p.get_by_role("button", name="이 키를 신뢰하고 등록").click()
            expect(p.locator("#hostkey .badge.ok")).to_be_visible()
            p.get_by_role("button", name="접속 점검").click()
            expect(p.locator(".flash")).to_contain_text("성공")
            vm = p.url
            p.screenshot(path=out / "host.png", full_page=True)

            # 2) failure classification: same VM, closed port
            add("닫힌 포트", "25499")
            p.get_by_role("button", name="호스트 키 조회").click()
            expect(p.locator(".flash.error")).to_contain_text("연결 거부")

            # 3) upload, interrupt, resume, verify
            p.goto(vm + "#transfer")
            p.fill("input[name=local]", str(sample))
            p.fill("input[name=remote]", "tac-browser-sample.bin")
            p.check("input[name=overwrite]")
            p.get_by_role("button", name="전송 시작").click()
            expect(p.locator("[data-state]")).to_contain_text("전송 중")
            for _ in range(180):
                if float(p.locator("[data-bar]").get_attribute("value") or 0) > 0 and p.locator("[data-bar]").evaluate("e => e.value") > 4 * 1024 * 1024:
                    break
                p.wait_for_timeout(500)
            else:
                raise AssertionError("progress did not advance")
            p.screenshot(path=out / "transfer-running.png")
            p.get_by_role("button", name="중단").click()
            expect(p.locator(".steps li.warn")).to_contain_text("중단")
            p.screenshot(path=out / "transfer-interrupted.png")
            p.get_by_role("button", name="이어 보내기").click()
            expect(p.locator(".steps li.done").last).to_contain_text("완료", timeout=180000)
            expect(p.locator(".okt")).to_have_text("두 값이 같습니다")
            p.screenshot(path=out / "transfer-verified.png", full_page=True)
            transfer = p.url

            # 4) each page at four sizes and two themes, no horizontal overflow
            pages = {"index": base + "/", "host": vm, "transfer": transfer, "audit": base + "/audit", "new": base + "/hosts/new"}
            for theme in ("light", "dark"):
                p.evaluate(f"localStorage.setItem('tac-theme','{theme}')")
                for w, h in SIZES:
                    p.set_viewport_size({"width": w, "height": h})
                    for name, url in pages.items():
                        p.goto(url)
                        expect(p.locator("html")).to_have_attribute("data-theme", theme)
                        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, w, theme)
                        p.screenshot(path=out / f"{name}-{theme}-{w}x{h}.png")
            assert not errors, errors
            b.close()
    finally:
        srv.shutdown()
        shutil.rmtree(root, ignore_errors=True)
    print("TAC browser check passed")


if __name__ == "__main__":
    main()
