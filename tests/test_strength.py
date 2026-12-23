"""Second build: quick connect, ~/.ssh helpers, remote listing, browser
terminal sessions, transfer queue and the new web routes. No network is
needed: ssh calls are replaced or pointed at a closed loopback port."""
import base64
import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tac.core import remote, ssh, terminal
from tac.core.ssh import Invalid, Result, Target
from tac.core.store import Store
from tac.core.transfer import Manager
from tac.web.app import create_app


class Quick(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(remote.parse_quick("ops@192.0.2.5"), ("ops", "192.0.2.5", 22))
        self.assertEqual(remote.parse_quick(" ops@server.example.com:2222 "), ("ops", "server.example.com", 2222))
        self.assertEqual(remote.parse_quick("ssh -p 2201 ops@h1"), ("ops", "h1", 2201))
        self.assertEqual(remote.parse_quick("ops@[2001:db8::1]:22"), ("ops", "2001:db8::1", 22))
        with mock.patch("getpass.getuser", return_value="me"):
            self.assertEqual(remote.parse_quick("h1"), ("me", "h1", 22))

    def test_rejects(self):
        for bad in ("", "ops@", "-oProxyCommand=x@h", "ops@h:99999", "ops@h;rm", "a b@h", "ops@h -o x"):
            with self.assertRaises(Invalid, msg=bad):
                remote.parse_quick(bad)


class SshDir(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / ".ssh").mkdir(mode=0o700)

    def key(self, name, mode=0o600):
        p = self.home / ".ssh" / name
        p.write_text("PRIVATE")
        os.chmod(p, mode)
        (self.home / ".ssh" / (name + ".pub")).write_text("ssh-ed25519 AAAA test")
        return p

    def test_keys_flags_wide_permissions(self):
        self.key("id_ed25519")
        self.key("loose", 0o644)
        found = {k["name"]: k["problem"] for k in remote.keys(self.home)}
        self.assertIsNone(found["id_ed25519"])
        self.assertIn("600", found["loose"])

    def test_new_key_names_never_overwrite(self):
        self.key("tac_ed25519")
        self.assertEqual(remote.new_key_path(self.home).name, "tac_ed25519_2")

    def test_make_key_is_private(self):
        path, res = remote.make_key(self.home)
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")
        self.assertTrue(path.with_suffix(".pub").read_text().startswith("ssh-ed25519 "))
        self.assertIn("-N", res.argv)

    def test_import_config(self):
        good = self.key("lab")
        self.key("open", 0o644)
        (self.home / ".ssh" / "config").write_text(
            "Host *\n  User nobody\n"
            "Host lab lab-alias\n  HostName 192.0.2.7\n  User ops\n  Port 2222\n  IdentityFile ~/.ssh/lab\n"
            "Host web-? \n  HostName 192.0.2.8\n"
            "Host bad\n  HostName -oProxyCommand=x\n"
            "Host loose\n  HostName loose.example\n  IdentityFile %d/.ssh/open\n"
            "Match host x\n  User y\n")
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            items = {i["name"]: i for i in remote.import_config(self.home)}
        self.assertEqual(set(items), {"lab", "loose"})
        self.assertEqual((items["lab"]["host"], items["lab"]["port"], items["lab"]["user"], items["lab"]["key"]),
                         ("192.0.2.7", 2222, "ops", str(good)))
        self.assertIsNone(items["loose"]["key"])
        self.assertIn("권한", items["loose"]["key_note"])

    def test_local_known_compares_blobs(self):
        t = Target("192.0.2.9", 2222, "ops")
        line = "[192.0.2.9]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
        other = "[192.0.2.9]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIK2fCbdbyoICQQL9LHnLmXr3K7nZUoHJk0LGHytp9Bnu"
        self.assertEqual(remote.local_known(self.home, t, [line]), "none")
        (self.home / ".ssh" / "known_hosts").write_text(line + "\n")
        self.assertEqual(remote.local_known(self.home, t, [line]), "match")
        self.assertEqual(remote.local_known(self.home, t, [other]), "differ")
        self.assertEqual(remote.local_known(self.home, Target("192.0.2.10", 22, "ops"), [line]), "none")

    def test_copy_id_keeps_strict_host_keys(self):
        argv = remote.copy_id_argv(Target("h", 2222, "ops"), Path("/k/known"), "/k/id.pub")
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("UserKnownHostsFile=/k/known", argv)
        self.assertEqual(argv[-1], "ops@h")


class Listing(unittest.TestCase):
    def fake(self, code, out):
        return mock.patch.object(ssh, "run", return_value=Result([], code, out, "", 0.1))

    def test_parse_and_sort(self):
        out = "/home/ops\n" + "\0".join([
            "f\tf\t12\t1700000000.5\t644\tb.txt", "d\td\t4096\t1700000000\t755\tzdir",
            "l\td\t9\t1700000000\t777\tlinkdir", "f\tf\t1\t1700000000\t600\t.hidden",
            "f\tf\t3\t1700000000\t644\ttab\tname", "garbage"]) + "\0"
        with self.fake(0, out) as run:
            cwd, entries, _, truncated = remote.listdir(Target("h", 22, "u"), Path("/k"), "/home/ops")
        argv = run.call_args[0][0]
        self.assertEqual(argv[-1].split()[-1], "/home/ops")   # path is "$1", never script text
        self.assertEqual(cwd, "/home/ops")
        self.assertEqual([e.name for e in entries], ["linkdir", "zdir", "b.txt", "tab\tname", ".hidden"])
        self.assertTrue(entries[0].link and entries[0].kind == "dir")
        self.assertFalse(truncated)

    def test_errors(self):
        with self.fake(3, ""), self.assertRaises(Invalid):
            remote.listdir(Target("h", 22, "u"), Path("/k"), "/nope")
        with self.fake(4, "/\n"), self.assertRaisesRegex(Invalid, "GNU find"):
            remote.listdir(Target("h", 22, "u"), Path("/k"))
        with self.assertRaises(Invalid):
            remote.listdir(Target("h", 22, "u"), Path("/k"), "a\nb")

    def test_path_helpers(self):
        self.assertEqual(remote.join("/a", "b c"), "/a/b c")
        for bad in ("../x", "x/y", "", ".."):
            with self.assertRaises(Invalid):
                remote.join("/a", bad)
        self.assertEqual(remote.parent("/a/b/"), "/a")
        self.assertEqual(remote.parent("/a"), "/")
        self.assertEqual(remote.crumbs("/a/b"), [("/", "/"), ("a", "/a"), ("b", "/a/b")])

    def test_link_loss_message(self):
        self.assertEqual(ssh.classify(255, "Timeout, server 127.0.0.1 not responding.\r\n\r\nConnection closed."), "timeout")


class Pty(unittest.TestCase):
    def collect(self, s, until, wait=5):
        pos, out, end = 0, b"", time.monotonic() + wait
        while time.monotonic() < end:
            data, pos, ended = s.since(pos)
            time.sleep(0.02)
            out += data
            if until in out or ended:
                break
        return out, pos

    def test_echo_exit_code_and_ring_offsets(self):
        s = terminal.Session(["sh", "-c", "printf 'ready> '; read x; echo got:$x; exit 4"], "o", "셸 · t")
        out, pos = self.collect(s, b"ready>")
        s.write(b"hello\n")
        more, _ = self.collect(s, b"got:hello")
        end = time.monotonic() + 5
        while not s.closed and time.monotonic() < end:
            time.sleep(0.05)
        self.assertIn(b"got:hello", out + more)
        self.assertEqual((s.code, s.outcome), (4, "remote_exit"))
        again, _, _ = s.since(0)
        self.assertTrue(again.startswith(b"ready>"))     # reload resumes from offset 0

    def test_ssh_failure_is_classified(self):
        s = terminal.Session(["sh", "-c", "echo 'ssh: connect to host h port 1: Connection refused' >&2; exit 255"], "o", "셸")
        self.collect(s, b"refused")
        end = time.monotonic() + 5
        while not s.closed and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(s.outcome, "refused")

    def test_close_kills_and_owner_is_enforced(self):
        terms = terminal.Terminals()
        s = terms.open(["sleep", "60"], "alice", "셸")
        self.assertIsNone(terms.get(s.id, "bob"))
        self.assertIs(terms.get(s.id, "alice"), s)
        s.close()
        self.assertTrue(s.closed)

    def test_session_limit(self):
        terms = terminal.Terminals()
        opened = [terms.open(["sleep", "30"], "o", "셸") for _ in range(terminal.MAX_SESSIONS)]
        with self.assertRaises(Invalid):
            terms.open(["sleep", "30"], "o", "셸")
        terms.close_all()
        self.assertTrue(all(s.closed for s in opened))


class Queue(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = Store(self.dir / "t.sqlite3")
        self.hid = self.store.add_host(name="h", host="h", port=22, user="u", key=None, note="")

    def test_restart_marks_running_as_interrupted(self):
        tid = self.store.add_transfer(host_id=self.hid, direction="download", local="/x", remote="/r", size=10)
        self.store.update_transfer(tid, state="running")
        Manager(self.store, self.dir / "k", self.dir, self.dir)
        self.assertEqual(self.store.transfer(tid)["state"], "interrupted")

    def test_full_slots_queue_then_cancel(self):
        m = Manager(self.store, self.dir / "k", self.dir, self.dir, max_active=0)
        tid = self.store.add_transfer(host_id=self.hid, direction="download", local="/x", remote="/r", size=10)
        m.start(tid)
        self.assertEqual(self.store.transfer(tid)["state"], "queued")
        m.cancel(tid)
        self.assertEqual(self.store.transfer(tid)["state"], "interrupted")

    def test_rate_and_eta(self):
        m = Manager(self.store, self.dir / "k", self.dir, self.dir)
        m.samples[1] = [(10.0, 0), (12.0, 2_000_000)]
        speed, left = m.rate(1, 10_000_000, 2_000_000)
        self.assertEqual((speed, left), (1_000_000, 8))
        self.assertEqual(m.rate(2, 10, 0), (None, None))


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "home").mkdir()
        self.app = create_app({"DATA_DIR": self.dir / "data", "HOME": self.dir / "home", "LAUNCH_TOKEN": "tok", "TERMINAL": False})
        self.c = self.app.test_client()
        self.c.get("/enter/tok")
        with self.c.session_transaction() as s:
            self.csrf = s["csrf"]
        store = self.app.extensions["tac"]["store"]
        self.hid = store.add_host(name="lab", host="127.0.0.1", port=1, user="ops", key=None, note="")

    def test_quick_connect_rejects_and_registers(self):
        for bad in ("-oProxyCommand=x", "ops@h;id"):
            r = self.c.post("/connect", data={"csrf": self.csrf, "address": bad}, follow_redirects=True)
            self.assertIn('class="flash error"', r.get_data(as_text=True), bad)
        self.assertEqual(len(self.app.extensions["tac"]["store"].hosts()), 1)
        r = self.c.post("/connect", data={"csrf": self.csrf, "address": "ops@127.0.0.1:2"})
        self.assertTrue(r.location.startswith("/hosts/"))
        page = self.c.get(r.location.split("#")[0]).get_data(as_text=True)
        self.assertIn("연결 거부", page)          # closed port, classified via one ssh probe

    def test_terminal_requires_host_key_and_owner(self):
        r = self.c.post(f"/hosts/{self.hid}/shell", data={"csrf": self.csrf}, follow_redirects=True)
        self.assertIn("호스트 키를 먼저", r.get_data(as_text=True))
        terms = self.app.extensions["tac"]["terms"]
        mine = terms.open(["sleep", "30"], self.csrf, "셸 · lab")
        other = terms.open(["sleep", "30"], "someone-else", "셸 · lab")
        self.assertEqual(self.c.get(f"/term/{mine.id}").location, f"/work?open={mine.id}")
        self.assertEqual(self.c.get(f"/term/{other.id}").status_code, 404)
        page = self.c.get("/work")
        self.assertIn(mine.id, page.get_data(as_text=True))
        self.assertNotIn(other.id, page.get_data(as_text=True))
        self.assertEqual(page.status_code, 200)
        self.assertIn("'unsafe-inline'", page.headers["Content-Security-Policy"])
        self.assertIn("script-src 'self';", page.headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", self.c.get("/").headers["Content-Security-Policy"])
        got = self.c.post("/term/poll", json={"wants": {other.id: 0}, "wait": 0}, headers={"X-CSRF": self.csrf}).get_json()
        self.assertEqual(got, {"items": {}, "gone": [other.id]})
        self.assertEqual(self.c.post(f"/term/{other.id}/close", json={}, headers={"X-CSRF": self.csrf}).status_code, 404)
        self.assertEqual(self.c.post(f"/term/{mine.id}/write", json={"data": ""}).status_code, 400)   # no CSRF
        ok = self.c.post(f"/term/{mine.id}/write", json={"data": base64.b64encode(b"x").decode()}, headers={"X-CSRF": self.csrf})
        self.assertEqual(ok.status_code, 200)
        self.c.post(f"/term/{mine.id}/close", json={}, headers={"X-CSRF": self.csrf})
        terms.close_all()
        self.assertTrue(mine.closed)

    def test_term_api_locked_without_session(self):
        fresh = self.app.test_client()
        for r in (fresh.post("/term/poll", json={}), fresh.get("/api/hosts"), fresh.get("/api/local")):
            self.assertEqual((r.status_code, r.get_json()), (401, {"error": "locked"}))

    def test_upload_rejects_unsafe_names_and_cleans_up(self):
        def put(name):
            data = {"csrf": self.csrf, "cwd": "/home/ops", "file": [(io.BytesIO(b"x"), name)]}
            return self.c.post(f"/hosts/{self.hid}/files/put", data=data, content_type="multipart/form-data").get_json()["items"][0]
        self.assertIn("보낼 수 없습니다", put("bad*name.txt")["error"])
        with mock.patch("tac.core.transfer.remote_stat", return_value=("file", 5)):   # the name is taken, no choice made
            got = put("ok.txt")
        self.assertTrue(got["taken"])
        got = put("ok.txt")
        self.assertIn("연결 거부", got["error"])          # closed port: refused before any transfer exists
        self.assertNotIn("tid", got)
        self.assertEqual(self.app.extensions["tac"]["store"].transfers(), [])
        self.assertEqual(list((self.dir / "data" / "uploads").rglob("*")), [])

    def test_download_file_only_when_verified(self):
        store = self.app.extensions["tac"]["store"]
        manager = self.app.extensions["tac"]["manager"]
        dest = manager.downloads() / "1-a.txt"
        dest.write_text("a")
        tid = store.add_transfer(host_id=self.hid, direction="download", local=str(dest), remote="/r/a.txt", size=1)
        self.assertEqual(self.c.get(f"/transfers/{tid}/file").status_code, 404)
        store.update_transfer(tid, state="verified")
        r = self.c.get(f"/transfers/{tid}/file")
        self.assertEqual((r.status_code, r.data), (200, b"a"))
        self.assertIn("a.txt", r.headers["Content-Disposition"])
        outside = store.add_transfer(host_id=self.hid, direction="download", local="/etc/hostname", remote="/r/h", size=1)
        store.update_transfer(outside, state="verified")
        self.assertEqual(self.c.get(f"/transfers/{outside}/file").status_code, 404)

    def test_new_key_is_attached_to_host(self):
        r = self.c.post("/keys/new", data={"csrf": self.csrf, "hid": self.hid})
        self.assertTrue(r.location.endswith("#auth"))
        key = self.app.extensions["tac"]["store"].host(self.hid)["key"]
        self.assertEqual(Path(key).name, "tac_ed25519")
        self.assertIn("tac_ed25519", self.c.get(f"/hosts/{self.hid}").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
