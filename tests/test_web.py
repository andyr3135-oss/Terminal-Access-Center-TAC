"""Web console boundaries with a temporary data dir; ssh calls are mocked."""
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tac.core.ssh import Result
from tac.web.app import create_app


class Web(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.app = create_app({"DATA_DIR": self.home / "data", "HOME": self.home, "LAUNCH_TOKEN": "tok", "TERMINAL": False, "TESTING": True})
        self.c = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def login(self):
        self.c.get("/enter/tok")
        html = self.c.get("/hosts/new").get_data(as_text=True)
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def test_locked_without_token(self):
        self.assertEqual(self.c.get("/").status_code, 401)
        self.assertEqual(self.c.get("/enter/wrong").status_code, 403)
        self.assertEqual(self.c.get("/enter/tok").status_code, 302)
        res = self.c.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("script-src 'self'", res.headers["Content-Security-Policy"])
        self.assertEqual(res.headers["Cache-Control"], "no-store")

    def test_csrf_required(self):
        self.login()
        self.assertEqual(self.c.post("/hosts/new", data={"name": "a"}).status_code, 400)

    def test_register_scan_trust_check(self):
        csrf = self.login()
        res = self.c.post("/hosts/new", data={"csrf": csrf, "name": "<b>vm</b>", "host": "127.0.0.1", "port": "2222", "user": "ops"})
        self.assertEqual(res.status_code, 302)
        page = self.c.get("/hosts/1").get_data(as_text=True)
        self.assertIn("&lt;b&gt;vm&lt;/b&gt;", page)
        self.assertNotIn("<b>vm</b>", page)
        self.assertIn("disabled", page.split("접속 점검</button>")[0][-200:])

        line = "[127.0.0.1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
        with patch("tac.core.ssh.scan", return_value=([line], Result(["ssh-keyscan"], 0, line, "", 0.1))):
            self.c.post("/hosts/1/scan", data={"csrf": csrf})
        page = self.c.get("/hosts/1").get_data(as_text=True)
        self.assertIn("SHA256:", page)
        self.assertIn("아직 신뢰하지 않았습니다", page)
        # Without the confirmation box nothing is trusted and the scan expires.
        self.c.post("/hosts/1/trust", data={"csrf": csrf})
        self.assertFalse((self.home / "data/known_hosts").exists())
        with patch("tac.core.ssh.scan", return_value=([line], Result(["ssh-keyscan"], 0, line, "", 0.1))):
            self.c.post("/hosts/1/scan", data={"csrf": csrf})
        self.c.post("/hosts/1/trust", data={"csrf": csrf, "confirm": "yes"})
        self.assertIn(line, (self.home / "data/known_hosts").read_text())

        with patch("tac.core.ssh.run", return_value=Result(["ssh"], 255, "", "Permission denied (publickey).", 0.4)):
            self.c.post("/hosts/1/check", data={"csrf": csrf})
        page = self.c.get("/hosts/1").get_data(as_text=True)
        self.assertIn("인증 실패", page)
        audit = self.c.get("/audit").get_data(as_text=True)
        for action in ["대상 등록", "호스트 키 조회", "호스트 키 등록", "접속 점검"]:
            self.assertIn(action, audit)

    def test_bad_input_is_rejected_with_message(self):
        csrf = self.login()
        page = self.c.post("/hosts/new", data={"csrf": csrf, "name": "a", "host": "-oProxyCommand=id", "port": "22", "user": "u"}).get_data(as_text=True)
        self.assertIn("호스트는 도메인 이름 또는 IP 주소", page)
        self.assertEqual(self.c.get("/hosts/1").status_code, 404)

    def test_terminal_disabled_and_transfer_guard(self):
        csrf = self.login()
        self.c.post("/hosts/new", data={"csrf": csrf, "name": "a", "host": "h.example", "port": "22", "user": "u"})
        res = self.c.post("/hosts/1/terminal", data={"csrf": csrf}, follow_redirects=True)
        self.assertIn("터미널 창을 열 수 없습니다", res.get_data(as_text=True))
        res = self.c.post("/hosts/1/transfers", data={"csrf": csrf, "direction": "upload", "local": "/etc/passwd", "remote": "x"}, follow_redirects=True)
        self.assertIn("홈 디렉터리 안", res.get_data(as_text=True))
        self.assertEqual(self.c.get("/transfers/1").status_code, 404)


if __name__ == "__main__":
    unittest.main()
