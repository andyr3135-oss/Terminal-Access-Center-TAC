"""PTAC side of the PIOC link, against a small stand-in for PIOC."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from tac.core import link as linking, ssh
from tac.core.ssh import Invalid
from tac.web.app import create_app

KEY = "ab" * 32
LINE = "192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


class Desk:
    def __init__(self, port=0):
        self.got, self.refuse, self.seal, self.server_name = [], "", True, "web-01"
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw, stamp = self.rfile.read(int(self.headers["Content-Length"])), self.headers["X-Link-Time"]
                m, status, answer = json.loads(raw), 200, {"ok": True}
                if self.headers["X-Link-Sign"] != linking.sign(KEY, stamp, raw, "to-pioc"):
                    status = 401
                elif outer.refuse and m["kind"] == "result":
                    status, answer = 400, {"error": outer.refuse}
                elif m["kind"] == "open":
                    answer = {"work": uuid.uuid4().hex, "ticket": 11, "title": "nginx.service 서비스 중단", "rank": "P2", "person": "이유나",
                              "server": outer.server_name, "service": "nginx.service"}
                elif m["kind"] == "result":
                    answer = {"status": "확인 대기"}
                if status == 200:
                    outer.got.append(m)
                body = json.dumps(answer).encode()
                self.send_response(status)
                if outer.seal:
                    self.send_header("X-Link-Sign", linking.sign(KEY, stamp, body, "from-pioc"))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass
        self.http = HTTPServer(("127.0.0.1", port), Handler)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()

    def kinds(self):
        return [m["kind"] + (":" + m["state"] if "state" in m else "") for m in self.got if m["kind"] != "hello"]

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class Linked(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.desk = Desk()
        self.addCleanup(lambda: self.desk.close())
        for name, fake in (("ssh_argv", lambda *a, **k: ["sh", "-c", "read line; exit 0"]),):
            p = mock.patch.object(ssh, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.app, self.c, self.csrf = self.make()
        self.x = self.app.extensions["tac"]
        self.addCleanup(self.x["terms"].close_all)
        self.link = self.x["link"]
        self.link.port = 8781
        self.link.connect(str(self.desk.port), KEY)
        self.hid = self.x["store"].add_host(name="웹 서버", host="192.0.2.10", port=22, user="ops")
        ssh.trust(self.x["known"], self.x["store"].target(self.x["store"].host(self.hid)), [LINE])

    def make(self):
        app = create_app({"DATA_DIR": self.home / "data", "HOME": self.home, "LAUNCH_TOKEN": "tok", "TERMINAL": False, "TESTING": True})
        c = app.test_client()
        c.get("/enter/tok")
        return app, c, re.search(r'name="csrf" content="([^"]+)"', c.get("/link").get_data(as_text=True)).group(1)

    def post(self, url, body):
        return self.c.post(url, json=body, headers={"X-CSRF": self.csrf})

    def until(self, test):
        end = time.time() + 5
        while not test() and time.time() < end:
            time.sleep(.02)
        self.assertTrue(test())

    def arrive(self):
        """Follow the PIOC button; returns (work id, address it leads to)."""
        res = self.c.get("/pioc/some-code")
        self.assertEqual(res.status_code, 302)
        return self.x["store"].q("select id from works order by rowid desc limit 1")[0]["id"], res.location

    def test_first_time_the_server_is_chosen_then_remembered(self):
        w, where = self.arrive()
        self.assertEqual(where, f"/works/{w}")
        page = self.c.get(where).get_data(as_text=True)
        self.assertIn("nginx.service 서비스 중단", page)
        self.assertNotIn("selected", page)          # no name matches: nothing is suggested
        self.assertIn("고르세요", self.c.post(where, data={"csrf": self.csrf, "hid": ""}).get_data(as_text=True))
        self.assertEqual(self.c.post(where, data={"csrf": self.csrf, "hid": self.hid}).location, f"/work?ticket={w}")
        w2, where = self.arrive()
        self.assertEqual(where, f"/work?ticket={w2}")
        self.assertEqual(self.x["terms"].items, {})      # a visit alone opens no connection
        self.x["store"].delete_host(self.hid)
        self.assertIn("/works/", self.arrive()[1])

    def test_first_look_fits_what_is_wrong(self):
        self.assertEqual(linking.look_command("a b.service"), "systemctl status --no-pager -l -- 'a b.service'")
        self.assertIn("free -h", linking.look_command("memory"))
        look = linking.look_command("disk:/srv/$(id); x")
        self.assertEqual(look.count("'/srv/$(id); x'"), 3)
        self.assertIsNone(linking.look_command(""))
        w, where = self.arrive()
        self.x["store"].x("update works set service='disk:/var' where id=?", (w,))
        self.assertIn("디스크 /var", self.c.get(where).get_data(as_text=True))
        self.assertIn("df -h -- /var;", self.c.get("/work").get_data(as_text=True))

    def test_same_name_is_only_suggested(self):
        self.x["store"].update_host(self.hid, name="WEB-01")
        w, where = self.arrive()
        self.assertEqual(where, f"/works/{w}")
        self.assertIn("selected", self.c.get(where).get_data(as_text=True))

    def test_ticket_without_a_server_remembers_only_itself(self):
        self.desk.server_name = ""
        w, where = self.arrive()
        self.c.post(where, data={"csrf": self.csrf, "hid": self.hid})
        self.assertIn("/work?", self.arrive()[1])
        self.assertEqual(self.x["store"].setting("servers", {}), {})

    def test_connection_and_result_are_reported_in_order(self):
        w, where = self.arrive()
        self.c.post(where, data={"csrf": self.csrf, "hid": self.hid})
        s = self.post("/api/sessions", {"hid": self.hid, "work": w}).get_json()
        self.assertEqual(s["work"], w)
        self.post(f"/term/{s['sid']}/write", {"data": "c2VjcmV0Cg=="})       # "secret" typed in the terminal
        self.until(lambda: self.x["store"].q("select 1 from accesses where ended is not null"))
        self.until(lambda: len(self.x["store"].q("select 1 from link_out")) == 2)
        got = self.post(f"/api/works/{w}/result", {"id": uuid.uuid4().hex, "note": "설정을 고쳤습니다", "done": True})
        self.assertEqual(got.get_json(), {"status": "확인 대기"})
        self.assertEqual(self.desk.kinds(), ["open", "session:opened", "session:closed", "result"])
        self.assertEqual(self.desk.got[-2]["ending"], "정상 종료")
        self.assertNotIn("secret", json.dumps(self.desk.got))
        self.assertEqual(self.link.work(w)["state"], "done")

    def test_ordinary_terminals_are_not_reported(self):
        s = self.post("/api/sessions", {"hid": self.hid}).get_json()
        self.assertIsNone(s["work"])
        self.assertEqual(self.x["store"].q("select * from link_out"), [])

    def test_records_wait_and_results_are_not_lost_silently(self):
        w, where = self.arrive()
        port = self.desk.port
        self.desk.close()
        aid = self.link.opened(self.link.work(w), "웹 서버")
        self.link.closed(aid, 5.0, "timeout")
        res = self.post(f"/api/works/{w}/result", {"id": uuid.uuid4().hex, "note": "설정을 고쳤습니다", "done": True})
        self.assertEqual(res.status_code, 400)
        self.assertIn("PIOC에 연결하지 못했습니다", res.get_json()["error"])
        self.assertEqual((self.link.view()["waiting"], self.link.view()["online"]), (2, False))
        self.desk = Desk(port)
        self.assertTrue(self.link.flush())
        self.assertEqual(self.desk.kinds(), ["session:opened", "session:closed"])
        self.desk.refuse = "담당자만 해결로 보고할 수 있습니다."
        res = self.post(f"/api/works/{w}/result", {"id": uuid.uuid4().hex, "note": "설정을 고쳤습니다", "done": True})
        self.assertIn("담당자만", res.get_json()["error"])
        self.assertEqual(self.link.work(w)["state"], "")

    def test_restart_marks_open_connections_unknown_and_one_ptac_speaks(self):
        w, _ = self.arrive()
        self.link.opened(self.link.work(w), "웹 서버")
        app, _, _ = self.make()
        new = app.extensions["tac"]["link"]
        self.assertTrue(new.start(8790))
        self.until(lambda: self.desk.kinds() == ["open", "session:opened", "session:closed"])
        self.assertIsNone([m for m in self.desk.got if m["kind"] == "session"][-1]["seconds"])
        self.assertIn(8790, [m["port"] for m in self.desk.got if m["kind"] == "hello"])
        third = self.make()[0].extensions["tac"]["link"]
        self.assertFalse(third.start(8791))
        with self.assertRaisesRegex(Invalid, "다른 PTAC"):
            third.connect(str(self.desk.port), KEY)
        new.held.close()

    def test_connecting_checks_the_other_side(self):
        for port, key in ((str(self.desk.port), "cd" * 32), ("80", KEY), ("", KEY), (str(self.desk.port), "x")):
            with self.assertRaises(Invalid):
                self.link.connect(port, key)
        self.desk.seal = False
        with self.assertRaisesRegex(Invalid, "확인하지 못했습니다"):
            self.link.connect(str(self.desk.port), KEY)
        self.assertEqual(os.stat(self.home / "data/link.json").st_mode & 0o777, 0o600)
        self.assertNotIn(KEY, self.c.get("/link").get_data(as_text=True))
        self.c.post("/link", data={"csrf": self.csrf, "action": "disconnect"})
        self.assertIsNone(self.link.conf())
        self.assertIn("연결되지 않았습니다", self.c.get("/pioc/x", follow_redirects=True).get_data(as_text=True))

    def test_code_is_not_spent_while_locked(self):
        res = self.app.test_client().get("/pioc/abc")
        self.assertEqual(res.status_code, 401)
        self.assertIn('href="/pioc/abc"', res.get_data(as_text=True))
        self.assertEqual(self.desk.kinds(), [])


if __name__ == "__main__":
    unittest.main()
