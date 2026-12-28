"""Browser check of the workspace and the two-pane file view, without a VM.

python -m tests.check_workspace [--out DIR]
ssh is replaced by this PC's own sh and sftp-server on temporary folders, so
every click runs the real server code. Nothing outside the temporary folder is
read or written. The real SSH path is covered by tests.check_browser.
"""
import argparse
import secrets
import shutil
import tempfile
import threading
from pathlib import Path
from unittest import mock

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from tac.core import ssh
from tac.web.app import create_app
from tests.test_hostile_server import SERVER

SIZES = [(1920, 1080), (1440, 900), (1280, 720), (390, 844)]
LINE = "{} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("artifacts/workspace"))
    ap.add_argument("--part", choices=["all", "flow", "pages"], default="all", help="the two parts are independent and can run side by side")
    args = ap.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="tac-work-"))
    home, srv = root / "home", root / "srv"
    (home / "docs").mkdir(parents=True), (srv / "logs").mkdir(parents=True)
    (home / "docs/report.txt").write_text("new report\n")
    (home / "docs/notes.md").write_text("notes\n")
    (srv / "report.txt").write_text("old report\n")
    (srv / "logs/app.log").write_text("line\n" * 50)
    (root / "rc").write_text(f"cd {srv}; PS1='\\[\\e]0;ops@demo: \\w\\a\\]ops@demo:\\w$ '\n")
    (srv / ".profile").write_text("")

    def fake(target, known, remote=None, batch=True, tty=False, mux=False):
        if remote is not None:
            return ["env", "-C", str(srv), f"HOME={srv}", *remote]      # what "the server" takes for its home
        # Like Ubuntu's default prompt: the title carries user@host: folder.
        return ["env", "-i", "TERM=xterm-256color", f"HOME={srv}", "bash", "--rcfile", str(root / "rc"), "-i"]
    mock.patch.object(ssh, "ssh_argv", fake).start()
    mock.patch.object(ssh, "sftp_argv", lambda *a, **k: ["sftp", "-q", "-D", SERVER, "-b", "-"]).start()

    token = secrets.token_urlsafe(16)
    app = create_app({"DATA_DIR": home / ".local/state/tac", "HOME": home, "LAUNCH_TOKEN": token, "TERMINAL": False})
    x = app.extensions["tac"]
    store = x["store"]
    for name, host, grp in (("web-01", "192.0.2.10", "운영"), ("web-02", "192.0.2.11", "운영"), ("db-01", "192.0.2.20", "운영"), ("실습 VM", "192.0.2.50", "실습")):
        hid = store.add_host(name=name, host=host, port=22, user="ops", grp=grp)
        ssh.trust(x["known"], store.target(store.host(hid)), [LINE.format(host)])
    x["link"].port = 8781
    store.x("insert into works(id,ticket,title,rank,server,service,person,hid,created) values(?,11,'nginx.service 서비스 중단','P2','web-01','nginx.service','이유나',1,datetime('now'))", ("0" * 32,))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    errors = []
    try:
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            ctx = b.new_context(viewport={"width": 1440, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
            p = ctx.new_page()
            p.set_default_timeout(10000)
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            p.goto(f"{base}/enter/{token}")
            p.evaluate("localStorage.setItem('tac-theme','dark')")
            pane = p.locator(".tabpanel:not([hidden]) .pane")
            text = lambda i=0: pane.nth(i).locator(".xterm-rows")
            tabs = p.locator("[role=tab]")
            ask = p.locator("dialog.ask")
            live = lambda i=0: expect(pane.nth(i).locator("[data-term-state]")).to_have_text("연결됨")

            if args.part != "pages":
                # 1) start tab: find and connect; the folder follows the shell
                p.goto(base + "/work")
                p.fill("input[name=start]", "운영 web")
                expect(p.locator(".tile")).to_have_count(2)
                p.keyboard.press("Enter")
                live()
                p.keyboard.type("echo A$((40+2)); cd logs\n")
                expect(text()).to_contain_text("A42")
                expect(pane.locator("header small")).to_have_text("~/logs")

                # 2) splits are separate sessions; keys work inside the terminal
                p.keyboard.press("Control+Shift+E")
                live(1)
                p.keyboard.type("echo second-$((1+1))\n")
                expect(text(1)).to_contain_text("second-2")
                assert "second-2" not in text(0).inner_text()
                p.keyboard.press("Control+Shift+O")
                live(2)
                assert len(x["terms"].items) == 3
                div = p.locator(".divider.right")
                box = div.bounding_box()
                before = pane.nth(0).bounding_box()["width"]
                p.mouse.move(box["x"] + 2, box["y"] + 200), p.mouse.down(), p.mouse.move(box["x"] - 180, box["y"] + 200), p.mouse.up()
                assert pane.nth(0).bounding_box()["width"] < before - 150
                p.screenshot(path=out / "split.png")

                # 3) paste: several lines and hidden characters are shown first
                pane.nth(0).locator(".screen").click()
                p.evaluate("navigator.clipboard.writeText('echo p1\\necho p2\\n')")
                p.keyboard.press("Control+Shift+V")
                expect(ask).to_contain_text("2줄")
                p.screenshot(path=out / "paste.png")
                p.keyboard.press("Enter")
                expect(text(0)).to_contain_text("p2")
                p.evaluate("navigator.clipboard.writeText('echo hid\\u001b[201~den')")
                p.keyboard.press("Shift+Insert")
                expect(ask).to_contain_text("제어 문자")
                ask.get_by_role("button", name="빼고 붙여넣기").click()
                expect(text(0)).to_contain_text("echo hid[201~den")
                p.keyboard.press("Control+c")

                # 4) find, zoom, rename a tab, right-click menu
                p.keyboard.press("Control+Shift+F")
                p.fill(".findbar input", "A42")
                p.keyboard.press("Enter")
                expect(p.locator(".findbar.miss")).to_have_count(0)
                p.fill(".findbar input", "no-such-text")
                p.keyboard.press("Enter")
                expect(p.locator(".findbar.miss")).to_have_count(1)
                p.keyboard.press("Escape")
                tabs.first.dblclick()
                ask.locator("input").fill("운영 점검")
                p.keyboard.press("Enter")
                expect(tabs.first).to_contain_text("운영 점검")
                pane.nth(0).locator(".screen").click(button="right")
                expect(p.locator(".menu")).to_contain_text("오른쪽으로 나누기")
                p.screenshot(path=out / "menu.png")
                p.keyboard.press("Escape")

                # 5) an ended pane stays readable; Enter connects again
                pane.nth(2).locator(".screen").click()
                p.keyboard.type("exit\n")
                expect(pane.nth(2).locator("[data-term-end]")).to_contain_text("정상 종료")
                p.keyboard.press("Enter")
                live(2)
                expect(text(2)).to_contain_text("다시 접속")

                # 6) reload: same tabs, same splits, same running shells
                sids = set(x["terms"].items)
                p.reload()
                expect(pane).to_have_count(3)
                expect(tabs.first).to_contain_text("운영 점검")
                for i in range(3):
                    live(i)
                expect(text(0)).to_contain_text("p2")
                assert {s for s, v in x["terms"].items.items() if not v.closed} <= sids

                # 7) files from the folder of the shell: upload, conflict, choice
                pane.nth(0).locator(".screen").click()
                p.keyboard.press("Control+Shift+S")
                left, right = p.locator(".tabpanel:not([hidden]) [data-side=local]"), p.locator(".tabpanel:not([hidden]) [data-side=remote]")
                expect(right.locator(".fmpath input")).to_have_value(str(srv / "logs"))
                right.get_by_role("button", name="상위 폴더").click()
                expect(right.locator("tr[data-name='report.txt']")).to_be_visible()
                left.get_by_role("button", name="docs/").click()
                left.locator("tr[data-name='report.txt'] td.num").click()
                left.locator("tr[data-name='notes.md'] td.num").click(modifiers=["Control"])
                left.get_by_role("button", name="서버로 올리기 →").click()
                expect(ask).to_contain_text("같은 이름이 있습니다")
                p.screenshot(path=out / "conflict.png")
                expect(right.locator("tr[data-name='notes.md']")).to_have_count(1)     # the free name went ahead
                assert (srv / "report.txt").read_text() == "old report\n"
                ask.get_by_role("button", name="덮어쓰기").click()
                badge = p.locator(".tabpanel:not([hidden]) [data-active] li [data-badge]")
                expect(badge.nth(1)).to_have_text("검증 완료")
                expect(badge.nth(0)).to_have_text("검증 완료")
                assert (srv / "report.txt").read_text() == "new report\n"

                # 8) drag back, rename, delete with a question
                right.locator("tr[data-name='logs']").drag_to(left.locator(".fmtable"))
                expect(left.locator("tr[data-name='logs']")).to_be_visible()
                assert (home / "docs/logs/app.log").read_text() == "line\n" * 50
                right.locator("tr[data-name='notes.md'] td.num").click()
                p.keyboard.press("F2")
                if not ask.is_visible():
                    right.get_by_role("button", name="이름 바꾸기 (F2)").click()
                ask.locator("input").fill("memo.md")
                p.keyboard.press("Enter")
                expect(right.locator("tr[data-name='memo.md']")).to_be_visible()
                right.locator("tr[data-name='memo.md'] td.num").click()
                right.get_by_role("button", name="삭제 (Delete)").click()
                expect(ask).to_contain_text("되돌릴 수 없습니다")
                ask.get_by_role("button", name="삭제").click()
                expect(right.locator("tr[data-name='memo.md']")).to_have_count(0)
                assert not (srv / "memo.md").exists() and (srv / "report.txt").exists()
                p.screenshot(path=out / "files-tab.png")

                # 9) host list: side by side with another host, group, favourite
                p.keyboard.press("Alt+1")
                expect(pane).to_have_count(3)
                p.locator(".hostline", has_text="db-01").first.click(button="right")
                p.get_by_role("menuitem", name="오른쪽에 나란히 접속").click()
                live(1)
                expect(pane).to_have_count(4)
                p.locator(".hostline", has_text="실습 VM").first.click(button="right")
                p.get_by_role("menuitem", name="즐겨찾기").click()
                expect(p.locator(".hostrows summary").first).to_contain_text("즐겨찾기")

                # 10) closing a tab with live shells asks first and then ends them
                p.keyboard.press("Control+Shift+D")
                expect(tabs).to_have_count(3)
                expect(pane.nth(3).locator("[data-term-state]")).to_have_text("연결됨")
                p.locator(".tabbox.on .tabx").click()
                expect(ask).to_contain_text("접속 4개")
                ask.get_by_role("button", name="끊고 닫기").click()
                expect(tabs).to_have_count(2)
                p.wait_for_timeout(500)
                assert len([s for s in x["terms"].items.values() if not s.closed]) == 4

                # 11) the toolbar: connect by name or address, register in a dialog, settings on the open terminal
                p.keyboard.press("Control+Shift+L")
                p.keyboard.type("web-02")
                expect(p.locator(".omnilist button")).to_have_count(1)
                p.screenshot(path=out / "omni.png")
                p.keyboard.press("Enter")
                live()
                expect(p.locator("[data-s=addr]")).to_have_text("ops@192.0.2.11")
                expect(p.locator("[data-s=state]")).to_have_text("연결됨")
                expect(p.locator(".hostline.live", has_text="web-02")).to_have_count(1)
                p.keyboard.press("Alt+Shift+N")
                expect(p.locator("dialog.sheet input[name=host]")).to_be_visible()
                p.screenshot(path=out / "new-dialog.png")
                p.keyboard.press("Escape")
                expect(p.locator("dialog")).to_have_count(0)
                before = p.locator("[data-s=size]").text_content()
                p.locator("[data-settings]").click()
                p.locator("dialog.sheet input[name=size]").fill("18")
                p.screenshot(path=out / "settings-dialog.png")
                p.locator("dialog.sheet").get_by_role("button", name="저장").click()
                expect(p.locator("dialog")).to_have_count(0)
                expect(p.locator("[data-s=zoom]")).to_have_text("18px")
                expect(p.locator("[data-s=size]")).not_to_have_text(before)
                p.locator("[data-s=zoom]").click()
                expect(p.locator("[data-s=zoom]")).to_have_text("14px")
                p.locator("[data-do=help]").click()
                expect(ask).to_contain_text("빠른 연결")
                p.screenshot(path=out / "help.png")
                p.keyboard.press("Escape")
                p.wait_for_timeout(800)      # the zoom is saved a moment later
                p.goto(base + "/settings")
                p.select_option("select[name=theme]", "dracula")
                p.fill("input[name=size]", "16")
                p.get_by_role("button", name="저장").click()
                expect(p.locator(".flash.ok")).to_be_visible()
                p.goto(base + "/")
                p.fill("[data-cards-find]", "실습")
                expect(p.locator("[data-host]:visible")).to_have_count(1)
                p.fill("[data-cards-find]", "")

            if args.part == "pages":
                p.goto(base + "/work")
                p.locator(".tile", has_text="web-01").click()
                live()
                p.keyboard.press("Control+Shift+E")
                live(1)
            if args.part != "pages":
                # a PIOC ticket: its bar over the terminal, the command left for the user to run, a report that fails keeps its text
                p.goto(base + "/work?ticket=" + "0" * 32)
                expect(p.locator(".tabpanel:not([hidden]) .ticketbar")).to_contain_text("nginx.service 서비스 중단")
                live()
                p.locator(".tabpanel:not([hidden]) .ticketbar").get_by_role("button", name="상태 명령 넣기").click()
                expect(text()).to_contain_text("systemctl status")
                p.locator(".tabpanel:not([hidden]) .ticketbar").get_by_role("button", name="처리 결과").click()
                p.get_by_label("처리 내용").fill("설정을 고치고 재시작했습니다.")
                errors_before = len(errors)
                p.get_by_role("button", name="해결로 보고").click()
                expect(p.locator("dialog .flash")).to_contain_text("PIOC가 연결되지 않았습니다")
                del errors[errors_before:]      # the refused request is in the console, as intended
                expect(p.get_by_label("처리 내용")).to_have_value("설정을 고치고 재시작했습니다.")
                p.get_by_role("button", name="취소").click()

            if args.part != "flow":
                # 12) four sizes and two themes
                for theme in ("light", "dark"):
                    p.evaluate(f"localStorage.setItem('tac-theme','{theme}')")
                    for w, h in SIZES:
                        p.set_viewport_size({"width": w, "height": h})
                        for name, url in {"index": "/", "work": "/work", "files": "/hosts/1/files", "settings": "/settings", "import": "/hosts/import", "host": "/hosts/1", "new": "/hosts/new", "audit": "/audit", "link": "/link", "ticket": f"/works/{'0' * 32}"}.items():
                            p.goto(base + url)
                            expect(p.locator("html")).to_have_attribute("data-theme", theme)
                            if name == "work":
                                p.keyboard.press("Alt+1")
                                live(0)
                                expect(text(0)).to_contain_text("ops@demo")
                            if name == "files":
                                expect(p.locator("tr[data-name='report.txt']").first).to_be_visible()
                            assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, w, theme)
                            p.screenshot(path=out / f"{name}-{theme}-{w}x{h}.png")
                        p.goto(base + "/work")
                        p.keyboard.press("Alt+Shift+T")
                        expect(p.locator(".tile").first).to_be_visible()
                        p.screenshot(path=out / f"start-{theme}-{w}x{h}.png")
                        p.keyboard.press("Alt+Shift+W")
            assert not errors, errors
            b.close()
    finally:
        server.shutdown()
        x["terms"].close_all()
        mock.patch.stopall()
        shutil.rmtree(root, ignore_errors=True)
    print("workspace check passed")


if __name__ == "__main__":
    main()
