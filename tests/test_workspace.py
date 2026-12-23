"""Workspace build: many terminals in one poll, groups, import and export,
settings, both sides of the file view, and overwriting without losing the old
file. No network: the "server" is this PC's own sh and sftp-server."""
import base64
import io
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tac.core import local, prefs, remote, sessions, ssh, terminal, transfer
from tac.core.ssh import Invalid, Target
from tac.core.store import Store
from tac.core.transfer import Manager
from tac.web.app import create_app
from tests.test_hostile_server import HOST, SERVER, local_ssh

XSH = "[CONNECTION]\r\nHost=192.0.2.7\r\nPort=2222\r\nProtocol={proto}\r\n[CONNECTION:AUTHENTICATION]\r\nUserName={user}\r\nPassword=SECRETSECRET==\r\nUserKey=office\r\n"


def xsh(proto="SSH", user="ops", enc="utf-16"):
    return XSH.format(proto=proto, user=user).encode(enc)


class Poll(unittest.TestCase):
    def setUp(self):
        self.terms = terminal.Terminals()
        self.addCleanup(self.terms.close_all)

    def test_one_request_serves_every_pane(self):
        a = self.terms.open(["sh", "-c", "sleep .2; printf AAA; exec cat"], "o", "셸", hid=1)
        b = self.terms.open(["cat"], "o", "셸", hid=2)
        got = self.terms.poll([(a, 0), (b, 0)], 5)
        self.assertEqual([(s.id, d) for s, d, _, _ in got], [(a.id, b"AAA")])
        start = time.monotonic()
        self.assertEqual(self.terms.poll([(a, a.end), (b, 0)], 0.3), [])     # nothing new: waits, then answers empty
        self.assertGreater(time.monotonic() - start, 0.25)

    def test_large_output_comes_in_steps_and_the_end_comes_last(self):
        s = self.terms.open(["sh", "-c", "head -c 600000 /dev/zero | tr '\\0' x"], "o", "셸")
        while not s.closed:
            time.sleep(0.02)
        pos, total, steps, ended = 0, 0, 0, False
        while not ended:
            data, pos, ended = s.since(pos)
            total, steps = total + len(data), steps + 1
            self.assertLessEqual(len(data), terminal.CHUNK)
        self.assertEqual((total, steps), (600000, 3))


class Bring(unittest.TestCase):
    home = Path("/home/someone")

    def test_xshell_folder(self):
        files = [("Sessions/운영/web.xsh", xsh()), ("Sessions/top.xsh", xsh(enc="utf-8")), ("Sessions/old.xsh", xsh(proto="TELNET")),
                 ("Sessions/anon.xsh", xsh(user="")), ("Sessions/evil.xsh", xsh(user="-oProxyCommand=id")), ("Sessions/x.bin", b"\0\1")]
        found, left = sessions.read_files(files, self.home)
        self.assertEqual([(f["name"], f["grp"], f["host"], f["port"], f["user"]) for f in found],
                         [("web", "운영", "192.0.2.7", 2222, "ops"), ("top", "", "192.0.2.7", 2222, "ops")])
        self.assertEqual([n for n, _ in left], ["old.xsh", "anon.xsh", "evil.xsh", "x.bin"])
        self.assertNotIn("SECRET", repr(found) + repr(left))

    def test_export_reads_back_the_same(self):
        d = Path(tempfile.mkdtemp())
        store = Store(d / "t.sqlite3")
        jump = store.add_host(name="점프 서버", host="192.0.2.1", port=22, user="ops", grp="운영")
        store.add_host(name="app", host="10.0.0.5", port=2200, user="app", grp="운영", jump_id=jump)
        store.add_host(name="APP", host="10.0.0.6", port=22, user="app")
        back = remote.parse_config(sessions.to_config(store.hosts(), d), d)
        self.assertEqual({(b["host"], b["port"], b["user"], b["grp"], bool(b["jump"])) for b in back},
                         {("192.0.2.1", 22, "ops", "운영", False), ("10.0.0.5", 2200, "app", "운영", True), ("10.0.0.6", 22, "app", "", False)})


class LocalSide(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()) / "home"
        self.data = self.home / ".local/state/tac"
        for p in (self.data, self.home / ".ssh", self.home / "docs"):
            p.mkdir(parents=True)
        (self.home / "docs/a.txt").write_text("a")
        (self.home / "out").symlink_to("/etc")

    def test_stays_inside_home(self):
        ls = local.listdir(self.home, self.data)
        self.assertNotIn(".ssh", [i["name"] for i in ls["items"]])
        self.assertEqual((ls["cwd"], ls["parent"]), ("~", None))
        self.assertFalse(next(i for i in ls["items"] if i["name"] == "out")["ok"])
        for bad in ("/etc", "~/out", "~/..", "~/.ssh", str(self.data), "docs", "~/none"):
            with self.assertRaises(Invalid, msg=bad):
                local.listdir(self.home, self.data, bad)
        for name in ("..", "", "a/b", ".ssh", "a\nb"):
            with self.assertRaises(Invalid, msg=name):
                local.child(self.home, self.data, "~", name)

    def test_changes(self):
        local.mkdir(self.home, self.data, "~/docs", "새 폴더")
        local.rename(self.home, self.data, "~/docs", "a.txt", "b.txt")
        self.assertEqual(sorted(os.listdir(self.home / "docs")), ["b.txt", "새 폴더"])
        with self.assertRaises(Invalid):
            local.rename(self.home, self.data, "~/docs", "b.txt", "새 폴더")
        for call in (lambda: local.rename(self.home, self.data, "~", ".local", "x"), lambda: local.trash(self.home, self.data, "~", [".local"])):
            with self.assertRaises(Invalid):        # TAC's own data is inside
                call()
        self.assertTrue(self.data.exists())


class RemoteSide(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for n in ("it's $(id).txt", "b.txt"):
            (self.dir / n).write_text(n)
        (self.dir / "keep").mkdir()
        (self.dir / "keep/k").write_text("k")
        (self.dir / "link").symlink_to("keep")

    def test_rename_and_delete(self):
        with local_ssh():
            remote.rename(HOST, Path("/k"), str(self.dir), "it's $(id).txt", "c d.txt")
            with self.assertRaisesRegex(Invalid, "이미"):
                remote.rename(HOST, Path("/k"), str(self.dir), "c d.txt", "b.txt")
            with self.assertRaisesRegex(Invalid, "이미"):
                remote.rename(HOST, Path("/k"), str(self.dir), "c d.txt", "keep")      # never moved into the folder
            remote.delete(HOST, Path("/k"), str(self.dir), ["link", "b.txt"])
            for bad in ([], [".."], ["../x"], ["a/b"]):
                with self.assertRaises(Invalid):
                    remote.delete(HOST, Path("/k"), str(self.dir), bad)
        self.assertEqual(sorted(os.listdir(self.dir)), ["c d.txt", "keep"])
        self.assertTrue((self.dir / "keep/k").exists())     # the link went, not what it points to


@unittest.skipUnless(SERVER, "sftp-server not installed")
class SafeOverwrite(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.home, self.srv = self.dir / "home", self.dir / "srv"
        self.home.mkdir(), self.srv.mkdir()
        self.store = Store(self.dir / "data/t.sqlite3")
        self.m = Manager(self.store, self.dir / "data/k", self.home, self.dir / "data")
        self.host = self.store.host(self.store.add_host(name="h", host="h", port=22, user="u"))
        self.src = self.home / "a.txt"
        self.src.write_text("new")
        self.dst = self.srv / "a.txt"
        for p in (local_ssh(), mock.patch.object(ssh, "sftp_argv", return_value=["sftp", "-q", "-D", SERVER, "-b", "-"])):
            p.start()
            self.addCleanup(p.stop)

    def run_one(self, tid, **k):
        self.m.start(tid, **k)
        end = time.monotonic() + 20
        while (self.m.running(tid) or self.store.transfer(tid)["state"] in transfer_live) and time.monotonic() < end:
            time.sleep(0.02)
        return self.store.transfer(tid)

    def up(self, conflict="ask"):
        return self.m.create(self.host, "upload", str(self.src), str(self.dst), conflict)

    def test_choices_for_a_taken_name(self):
        self.dst.write_text("old")
        self.dst.chmod(0o640)
        with self.assertRaisesRegex(Invalid, "같은 이름이 있습니다"):
            self.up()
        with self.assertRaises(transfer.Skipped):
            self.up("skip")
        with self.assertRaises(Invalid):
            self.up("whatever")
        self.assertEqual(self.run_one(self.up("rename"))["remote"], str(self.srv / "a (2).txt"))
        self.assertEqual(self.dst.read_text(), "old")
        self.assertEqual(self.run_one(self.up("overwrite"))["state"], "verified")
        self.assertEqual((self.dst.read_text(), self.dst.stat().st_mode & 0o777), ("new", 0o640))
        self.assertEqual(sorted(os.listdir(self.srv)), ["a (2).txt", "a.txt"])       # no temporary file left

    def test_old_file_survives_a_failed_overwrite(self):
        self.dst.write_text("old")
        tid = self.up("overwrite")
        with mock.patch.object(ssh, "sftp_argv", return_value=["false"]):
            self.assertNotEqual(self.run_one(tid)["state"], "verified")
        self.assertEqual(self.dst.read_text(), "old")
        self.assertEqual(self.run_one(tid, resume=True)["state"], "verified")
        self.assertEqual(self.dst.read_text(), "new")

    def test_a_name_taken_meanwhile_is_not_replaced(self):
        tid = self.up()
        self.dst.write_text("someone else")
        row = self.run_one(tid)
        self.assertEqual((row["state"], self.dst.read_text()), ("failed", "someone else"))
        self.m.discard(tid)
        self.assertEqual(os.listdir(self.srv), ["a.txt"])       # the temporary file went with the record
        self.assertIsNone(self.store.transfer(tid))

    def test_overwriting_a_link_keeps_the_link(self):
        (self.srv / "real.txt").write_text("old")
        self.dst.symlink_to("real.txt")
        self.assertEqual(self.run_one(self.up("overwrite"))["state"], "verified")
        self.assertTrue(self.dst.is_symlink())
        self.assertEqual((self.srv / "real.txt").read_text(), "new")

    def test_download_into_a_chosen_folder(self):
        self.dst.write_text("remote")
        tid = self.m.create(self.host, "download", "", str(self.dst), "overwrite", into=self.home)
        self.assertEqual(self.run_one(tid)["state"], "verified")
        self.assertEqual((self.src.read_text(), os.listdir(self.home)), ("remote", ["a.txt"]))

    def test_merging_a_folder_never_writes_through_a_link(self):
        (self.srv / "d").mkdir()
        (self.srv / "d/x.txt").write_text("remote")
        (self.home / "d").mkdir()
        (self.home / "victim").write_text("mine")
        (self.home / "d/x.txt").symlink_to(self.home / "victim")
        with self.assertRaisesRegex(Invalid, "링크"):
            self.m.create(self.host, "download", "", str(self.srv / "d"), "overwrite", into=self.home)
        (self.home / "d/x.txt").unlink()
        (self.home / "d/own.txt").write_text("own")
        row = self.run_one(self.m.create(self.host, "download", "", str(self.srv / "d"), "overwrite", into=self.home))
        self.assertEqual(row["state"], "verified", row["message"])
        self.assertEqual(sorted(os.listdir(self.home / "d")), ["own.txt", "x.txt"])


transfer_live = ("ready", "queued", "running", "verifying")


class Old(unittest.TestCase):
    def test_older_database_keeps_its_rows(self):
        path = Path(tempfile.mkdtemp()) / "t.sqlite3"
        new = Store(path)
        hid = new.add_host(name="h", host="h", port=22, user="u")
        tid = new.add_transfer(host_id=hid, direction="upload", local="/l", remote="/r", size=1)
        with sqlite3.connect(path) as con:
            for table, col in (("hosts", "grp"), ("hosts", "fav"), ("hosts", "used"), ("transfers", "part"), ("transfers", "clobber")):
                con.execute(f"alter table {table} drop column {col}")
            con.execute("drop table settings")
        con.close()
        store = Store(path)
        self.assertEqual((store.host(hid)["grp"], store.host(hid)["fav"], store.transfer(tid)["part"]), ("", 0, None))
        # A transfer from before keeps writing to its own name when resumed.
        self.assertEqual(transfer.ends(store.transfer(tid)), ("/l", "/r"))

    def test_settings(self):
        store = Store(Path(tempfile.mkdtemp()) / "t.sqlite3")
        self.assertEqual(prefs.load(store), prefs.DEFAULTS)
        prefs.save(store, {"size": "18", "theme": "dracula"})
        self.assertEqual((prefs.load(store)["size"], prefs.load(store)["theme"], prefs.load(store)["line"]), (18, "dracula", 1.15))
        for bad in ({"size": 99}, {"size": "x"}, {"theme": "no"}, {"theme": ["ptac"]}, {"blink": "yes"}, {"zzz": 1}, {"line": float("nan")}):
            with self.assertRaises(Invalid, msg=bad):
                prefs.save(store, bad)

    def test_shared_connection_only_for_short_commands(self):
        d = Path(tempfile.mkdtemp())
        t = Target("h", 22, "u", key="/k1")
        self.assertIn("ControlMaster=auto", ssh.ssh_argv(t, d / "k", ["true"], mux=True))
        self.assertNotIn("ControlMaster=auto", ssh.ssh_argv(t, d / "k", ["true"]))
        self.assertNotEqual(ssh.mux_path(t, d / "k"), ssh.mux_path(Target("h", 22, "u", key="/k2"), d / "k"))


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "home/docs").mkdir(parents=True)
        self.app = create_app({"DATA_DIR": self.dir / "data", "HOME": self.dir / "home", "LAUNCH_TOKEN": "tok", "TERMINAL": False})
        self.c = self.app.test_client()
        self.c.get("/enter/tok")
        with self.c.session_transaction() as s:
            self.csrf = s["csrf"]
        x = self.app.extensions["tac"]
        self.store, self.known, self.terms = x["store"], x["known"], x["terms"]
        self.addCleanup(self.terms.close_all)
        self.hid = self.store.add_host(name="lab", host="127.0.0.1", port=1, user="ops")

    def api(self, url, **body):
        r = self.c.post(url, json=body, headers={"X-CSRF": self.csrf})
        return r.status_code, r.get_json()

    def test_every_change_needs_csrf(self):
        for url in ("/api/sessions", "/api/connect", "/api/prefs", "/api/local/mkdir", "/api/local/delete", "/term/poll", f"/api/hosts/{self.hid}/delete",
                    f"/api/hosts/{self.hid}/files/delete", f"/api/hosts/{self.hid}/copy", "/hosts/import", "/hosts/import/files", "/settings"):
            self.assertEqual(self.c.post(url, json={}).status_code, 400, url)
        self.assertIsNotNone(self.store.host(self.hid))

    def test_open_needs_host_key_then_polls(self):
        code, got = self.api("/api/sessions", hid=self.hid)
        self.assertEqual((code, got["url"]), (409, f"/hosts/{self.hid}#hostkey"))
        ssh.trust(self.known, self.store.target(self.store.host(self.hid)), ["[127.0.0.1]:1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"])
        code, got = self.api("/api/sessions", hid=self.hid, cols=90, rows=20)
        self.assertEqual((code, got["hid"]), (200, self.hid))
        pos, item = 0, {}
        for _ in range(20):
            _, r = self.api("/term/poll", wants={got["sid"]: pos}, wait=2)
            item = r["items"].get(got["sid"], {})
            pos = item.get("pos", pos)
            if item.get("closed"):
                break
        self.assertEqual(item["outcome"], "refused")
        self.assertTrue(self.store.host(self.hid)["used"])
        self.assertEqual(set(self.api("/term/poll", wants={"nope": 0, got["sid"]: "x"})[1]["gone"]), {"nope", got["sid"]})
        self.assertEqual(self.api("/term/poll", wants=[1])[0], 400)

    def test_groups_favourites_and_delete(self):
        self.assertTrue(self.api(f"/api/hosts/{self.hid}/fav")[1]["hosts"][0]["fav"])
        self.assertEqual(self.api(f"/api/hosts/{self.hid}/group", group=" 운영 ")[1]["hosts"][0]["group"], "운영")
        self.assertEqual(self.api(f"/api/hosts/{self.hid}/group", group="x" * 41)[0], 400)
        self.assertIn("운영", self.c.get("/").get_data(as_text=True))
        self.assertEqual(self.api(f"/api/hosts/{self.hid}/delete")[1]["hosts"], [])

    def test_edit_address_drops_the_old_host_key(self):
        ssh.trust(self.known, self.store.target(self.store.host(self.hid)), ["[127.0.0.1]:1 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"])
        form = {"csrf": self.csrf, "name": "lab2", "host": "127.0.0.1", "port": "1", "user": "ops", "grp": "실습", "note": ""}
        self.c.post(f"/hosts/{self.hid}/edit", data=form)
        self.assertEqual(self.store.host(self.hid)["grp"], "실습")
        self.assertIn("AAAA", self.known.read_text())           # a new name is not a new server
        self.c.post(f"/hosts/{self.hid}/edit", data={**form, "port": "2"})
        self.assertNotIn("AAAA", self.known.read_text())
        self.store.add_host(name="other", host="h2", port=22, user="ops")
        r = self.c.post(f"/hosts/{self.hid}/edit", data={**form, "host": "h2", "port": "22"}, follow_redirects=True)
        self.assertIn("이미 등록되어", r.get_data(as_text=True))

    def test_import_preview_then_pick(self):
        data = {"csrf": self.csrf, "file": [(io.BytesIO(xsh()), "web.xsh"), (io.BytesIO(b"junk"), "a.txt")], "rel": ["S/운영/web.xsh", "S/a.txt"]}
        page = self.c.post("/hosts/import/files", data=data, content_type="multipart/form-data").get_data(as_text=True)
        self.assertIn("ops@192.0.2.7:2222", page)
        self.assertIn("a.txt", page)
        self.assertEqual(len(self.store.hosts()), 1)            # nothing yet: this was the preview
        token = page.split('name="token" value="')[1].split('"')[0]
        self.c.post("/hosts/import", data={"csrf": self.csrf, "token": token, "pick": "0"})
        h = self.store.find_host("192.0.2.7", 2222, "ops", None)
        self.assertEqual((h["name"], h["grp"], h["key"]), ("web", "운영", None))
        again = self.c.post("/hosts/import", data={"csrf": self.csrf, "token": token, "pick": "0"}, follow_redirects=True)
        self.assertIn("만료", again.get_data(as_text=True))

    def test_file_routes_answer_with_a_sentence(self):
        self.assertEqual(self.c.get("/api/local").get_json()["items"][0]["name"], "docs")
        self.assertEqual(self.c.get("/api/local?path=/etc").status_code, 400)
        r = self.c.get(f"/api/hosts/{self.hid}/ls")
        self.assertEqual(r.status_code, 400)
        self.assertIn("error", r.get_json())
        self.assertEqual(self.api("/api/local/mkdir", cwd="~", name="새것")[0], 200)
        self.assertTrue((self.dir / "home/새것").is_dir())
        self.assertEqual(self.api("/api/local/mkdir", cwd="~", name=["x"])[0], 400)
        self.assertEqual(self.api(f"/api/hosts/{self.hid}/copy", direction="upload", local="~", remote="docs", names=["docs"])[0], 400)
        self.assertEqual(self.api(f"/api/hosts/{self.hid}/copy", direction="upload", local="~", remote="/", names="docs")[0], 400)

    def test_terminal_page_alone_allows_inline_style(self):
        self.assertIn("'unsafe-inline'", self.c.get("/work").headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", self.c.get(f"/hosts/{self.hid}/files").headers["Content-Security-Policy"])
        ok = self.c.post(f"/term/{self.terms.open(['cat'], self.csrf, '셸').id}/write",
                         json={"data": base64.b64encode(b"x").decode(), "cols": "9", "rows": None}, headers={"X-CSRF": self.csrf})
        self.assertEqual(ok.status_code, 200)


if __name__ == "__main__":
    unittest.main()
