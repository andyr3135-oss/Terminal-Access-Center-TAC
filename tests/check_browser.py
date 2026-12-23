"""Browser check against a real SSH target (the isolated LAC lab VM by default).

python -m tests.check_browser [--out DIR]
Env: TAC_LIVE_HOST/PORT/USER/KEY override the target. Uses a temporary home
and data dir; on the target only ~/sample.bin, ~/tac-browser-sample.bin and
the folder ~/project are written.

Flow: locked page → quick connect → host key confirmation → key check →
closed-port classification → browser terminal (type, run, exit) → file
browser upload with progress → interrupt and resume → SHA-256 verified →
download back to the browser → a target behind a jump host (the VM reaching
its own port 22) → folder upload through the jump, verified per file →
folder download → every page at four sizes and two themes.
"""
import argparse
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

# Every action here waits for at least one ssh round trip to a slow TCG VM.
expect.set_options(timeout=60000)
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
    (home / ".ssh").mkdir(parents=True, mode=0o700)
    key = home / ".ssh/lab_ed25519"
    shutil.copyfile(os.path.expanduser(KEY), key)
    os.chmod(key, 0o600)
    pub = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True, check=True).stdout
    key.with_suffix(".pub").write_text(pub)
    (home / ".ssh/config").write_text(
        "Host lab-vm\n  HostName %s\n  Port %s\n  User %s\n  IdentityFile ~/.ssh/lab_ed25519\n"
        "Host web-01\n  HostName 192.0.2.20\n  User deploy\n" % (HOST, PORT, USER))
    sample_dir = home / "Documents"
    sample_dir.mkdir()
    sample = sample_dir / "sample.bin"
    sample.write_bytes(os.urandom(24 * 1024 * 1024))
    project = sample_dir / "project"
    (project / "docs/회의 기록").mkdir(parents=True)
    (project / "src").mkdir()
    (project / "README.md").write_text("# project\n")
    (project / "docs/회의 기록/12월.txt").write_text("회의\n" * 200)
    (project / "src/data.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    for i in range(8):
        (project / f"src/part-{i}.txt").write_text(f"part {i}\n" * 100)
    token = secrets.token_urlsafe(16)
    app = create_app({"DATA_DIR": data, "HOME": home, "LAUNCH_TOKEN": token, "TERMINAL": False, "LIMIT_KBIT": 6000})
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    errors = []
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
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
            expect(p.locator("input[name=start]")).to_be_visible()
            p.screenshot(path=out / "empty.png")

            def quick(address, with_key=True):
                p.goto(base + "/")
                p.fill(".quickform input[name=address]", address)
                if with_key:
                    p.select_option("select[name=key]", str(key))
                p.get_by_role("button", name="접속 준비 →").click()

            # 1) one line → fingerprint shown → confirmation required → key check
            quick(f"{USER}@{HOST}:{PORT}")
            expect(p.locator("#hostkey .fp").first).to_contain_text("SHA256:")
            expect(p.locator("#hostkey .callout")).to_contain_text("처음 보는 서버")
            expect(p.get_by_role("button", name=">_ 터미널 열기")).to_be_disabled()
            p.screenshot(path=out / "hostkey.png")
            p.get_by_role("button", name="이 키를 신뢰하고 등록").click()   # blocked: box unchecked
            expect(p.locator("input[name=confirm]")).to_be_visible()
            p.check("input[name=confirm]")
            p.get_by_role("button", name="이 키를 신뢰하고 등록").click()
            expect(p.locator("#hostkey .badge.ok")).to_be_visible()
            p.get_by_role("button", name="접속 점검").click()
            expect(p.locator(".flash")).to_contain_text("성공")
            vm = p.url.split("#")[0]
            p.screenshot(path=out / "host.png", full_page=True)

            # 2) failure classification: same VM, closed port
            quick(f"{USER}@{HOST}:25499", with_key=False)
            expect(p.locator(".flash.error")).to_contain_text("연결 거부")

            # 3) browser terminal: type a command, read its output, exit
            p.goto(vm)
            p.get_by_role("button", name=">_ 터미널 열기").click()
            rows = p.locator(".xterm-rows")
            expect(rows).to_contain_text("$", timeout=60000)
            expect(p.locator("[data-term-state]")).to_have_text("연결됨")
            p.locator(".xterm-helper-textarea").focus()
            p.keyboard.type("clear; echo TAC-$((6*7)) && uname -s && ls\n")
            expect(rows).to_contain_text("TAC-42")
            expect(rows).to_contain_text("Linux")
            expect(rows).to_contain_text("reports")
            p.screenshot(path=out / "terminal.png")
            p.keyboard.type("exit\n")
            expect(p.locator("[data-term-end]")).to_contain_text("정상 종료")
            p.get_by_role("button", name="다시 접속 (Enter)").click()       # a fresh session for the page matrix
            expect(p.locator("[data-term-state]")).to_have_text("연결됨")
            expect(p.locator(".xterm-rows")).to_contain_text("다시 접속")
            p.locator(".pane .screen").click()
            p.keyboard.type("cd reports\n")
            expect(p.locator(".pane header small")).to_have_text("~/reports")    # announced by Ubuntu's own prompt
            p.keyboard.press("Control+Shift+S")
            expect(p.locator("[data-side=remote] .fmpath input")).to_have_value(re.compile("/reports$"))
            p.keyboard.press("Alt+Shift+W")
            term = base + "/work"

            left, right = p.locator("[data-side=local]"), p.locator("[data-side=remote]")
            queue = p.locator("[data-active] li").first

            def choose_overwrite(started):
                """The name may be left from an earlier run on this VM."""
                ask = p.locator("dialog.ask")
                expect(ask.or_(started)).to_be_visible()
                if ask.is_visible():
                    ask.get_by_role("button", name="덮어쓰기").click()
                expect(started).to_be_visible()

            def goto_local(folder):
                expect(left.locator("footer small")).to_contain_text("개")
                left.locator(".fmpath input").fill(folder)
                p.keyboard.press("Enter")
                expect(left.locator("tr[data-name]").first).to_be_visible()

            # 4) file browser: pick a file → TAC → sftp with live progress
            p.goto(vm + "/files")
            expect(right.locator(".fmpath input")).to_have_value(re.compile(f"/{USER}$"))
            goto_local("~/Documents")
            p.screenshot(path=out / "files.png")
            left.locator("tr[data-name='sample.bin'] td.num").click()
            left.get_by_role("button", name="서버로 올리기 →").click()
            choose_overwrite(queue.get_by_role("button", name="중단"))
            bar = queue.locator("[data-bar]")
            for _ in range(180):
                if bar.is_visible() and bar.evaluate("e => e.value") > 4 * 1024 * 1024:
                    break
                p.wait_for_timeout(500)
            else:
                raise AssertionError("upload progress did not advance")
            expect(queue.locator("[data-line]")).to_contain_text("/s")
            p.screenshot(path=out / "files-uploading.png")

            # 5) interrupt and resume the same upload, then verify
            queue.locator("a").first.click()
            p.get_by_role("button", name="중단").click()
            expect(p.locator(".steps li.warn")).to_contain_text("중단")
            p.screenshot(path=out / "transfer-interrupted.png")
            p.get_by_role("button", name="이어 보내기").click()
            expect(p.locator(".steps li.done").last).to_contain_text("완료", timeout=180000)
            expect(p.locator(".okt")).to_have_text("두 값이 같습니다")
            p.screenshot(path=out / "transfer-verified.png", full_page=True)
            transfer = p.url

            # 6) download it back and save through the browser
            p.goto(vm + "/files")
            goto_local("~/Documents/project")
            right.locator("tr[data-name='sample.bin'] td.num").click()
            right.get_by_role("button", name="← 이 PC로 받기").click()
            got = sample_dir / "project/sample.bin"
            expect(left.locator("tr[data-name='sample.bin']")).to_be_visible(timeout=180000)
            assert got.read_bytes() == sample.read_bytes(), "downloaded bytes differ"
            got.unlink()
            p.screenshot(path=out / "files-done.png")

            # 7) a target behind a jump host: the VM reaches its own sshd on port 22
            p.goto(base + "/")
            p.fill(".quickform input[name=address]", f"{USER}@127.0.0.1:22")
            p.select_option("select[name=key]", str(key))
            p.select_option("select[name=jump_id]", label=f"경유 · {HOST}:{PORT}")
            p.get_by_role("button", name="접속 준비 →").click()
            expect(p.locator(".head .route")).to_contain_text(f"{HOST}:{PORT}")
            expect(p.locator("#hostkey .fp").first).to_contain_text("SHA256:")
            p.check("input[name=confirm]")
            p.get_by_role("button", name="이 키를 신뢰하고 등록").click()
            expect(p.locator("#hostkey .badge.ok")).to_be_visible()
            p.get_by_role("button", name="접속 점검").click()
            expect(p.locator(".flash")).to_contain_text("성공")
            inner = p.url.split("#")[0]
            expect(p.locator("#route select[name=jump_id]")).to_have_value(re.compile(r"\d+"))
            p.screenshot(path=out / "jump.png", full_page=True)

            # 8) folder upload through the jump: picked in the browser, verified per file
            p.goto(inner + "/files")
            goto_local("~/Documents")
            left.locator("tr[data-name='project'] td.num").click()
            left.get_by_role("button", name="서버로 올리기 →").click()
            choose_overwrite(queue.get_by_text("project/"))
            queue.locator("a").first.click()
            expect(p.locator(".steps li.done").last).to_contain_text("완료", timeout=240000)
            expect(p.locator("[data-message]")).to_contain_text("파일 11개의 SHA-256이 모두 같습니다")
            p.screenshot(path=out / "transfer-folder.png", full_page=True)
            folder_transfer = p.url

            # 9) the same folder back as a zip
            p.goto(inner + "/files")
            goto_local("~/Documents")
            (home / "back").mkdir()
            goto_local("~")
            left.get_by_role("button", name="back/").click()
            expect(left.locator(".fmpath input")).to_have_value("~/back")
            right.locator("tr[data-name='project'] td.num").click()
            right.get_by_role("button", name="← 이 PC로 받기").click()
            expect(left.locator("tr[data-name='project']")).to_be_visible(timeout=240000)
            expect(queue.locator("[data-badge]")).to_have_text("검증 완료", timeout=240000)
            p.screenshot(path=out / "files-folder.png")
            same = lambda root: {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file()}
            assert same(home / "back/project") == same(project), "folder bytes differ"

            # 10) every page at four sizes and two themes, no horizontal overflow
            pages = {"index": base + "/", "host": vm, "files": vm + "/files", "terminal": term, "settings": base + "/settings",
                     "transfer": transfer, "audit": base + "/audit", "new": base + "/hosts/new", "import": base + "/hosts/import",
                     "jump": inner, "folder": folder_transfer}
            for theme in ("light", "dark"):
                p.evaluate(f"localStorage.setItem('tac-theme','{theme}')")
                for w, h in SIZES:
                    p.set_viewport_size({"width": w, "height": h})
                    for name, url in pages.items():
                        p.goto(url)
                        expect(p.locator("html")).to_have_attribute("data-theme", theme)
                        if name == "terminal":
                            expect(p.locator(".tabpanel:not([hidden]) .xterm-rows")).to_contain_text("$")
                            assert p.evaluate("""(() => { const s = document.querySelector('.tabpanel:not([hidden]) .screen').getBoundingClientRect();
                                const r = document.querySelector('.tabpanel:not([hidden]) .xterm-screen').getBoundingClientRect();
                                return r.right <= s.right + 1; })()"""), ("terminal wider than its box", w)
                        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, w, theme)
                        p.screenshot(path=out / f"{name}-{theme}-{w}x{h}.png")
            assert not errors, errors
            b.close()
    finally:
        srv.shutdown()
        app.extensions["tac"]["terms"].close_all()
        shutil.rmtree(root, ignore_errors=True)
    print("TAC browser check passed")


if __name__ == "__main__":
    main()
