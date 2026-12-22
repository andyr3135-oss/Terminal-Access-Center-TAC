"""Third build: jump hosts (ssh -W through a registered host) and folder
transfers planned by TAC. No network is needed: ssh calls are replaced or
pointed at a closed loopback port."""
import io
import os
import shlex
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tac.core import remote, ssh, transfer
from tac.core.ssh import Invalid, Result, Target
from tac.core.store import Store
from tac.core.transfer import Manager, Tree, local_tree, plan_folder
from tac.web.app import create_app

JUMP = Target("bastion.example.com", 2222, "ops", "/home/u/.ssh/k%1")
INNER = Target("10.0.0.5", 22, "app", None, JUMP)


def opt(argv, name):
    """Value of the first `-o name=...` (the one ssh uses)."""
    for i, word in enumerate(argv):
        if word == "-o" and argv[i + 1].startswith(name + "="):
            return argv[i + 1].split("=", 1)[1]
    return None


class JumpArgv(unittest.TestCase):
    def test_proxy_command_is_strict_and_escaped(self):
        argv = ssh.ssh_argv(INNER, Path("/data/known_hosts"), ["true"])
        proxy = opt(argv, "ProxyCommand")
        self.assertIsNotNone(proxy)
        hop = shlex.split(proxy.replace("%%", "%"))
        self.assertEqual(hop[0], "ssh")
        self.assertEqual(opt(hop, "StrictHostKeyChecking"), "yes")
        self.assertEqual(opt(hop, "UserKnownHostsFile"), "/data/known_hosts")
        self.assertEqual(opt(hop, "BatchMode"), "yes")
        self.assertIn("-W", hop)
        self.assertEqual(hop[hop.index("-W") + 1], "10.0.0.5:22")
        self.assertEqual(hop[-2:], ["--", "bastion.example.com"])
        self.assertIn("/home/u/.ssh/k%%1", proxy)       # ssh would expand a bare %
        self.assertEqual(opt(argv, "HostKeyAlias"), INNER.known_name)
        self.assertEqual(argv[-2:], ["10.0.0.5", "true"])

    def test_route_has_its_own_host_key_name(self):
        direct = Target("10.0.0.5", 22, "app")
        self.assertEqual(direct.known_name, "10.0.0.5")
        self.assertNotEqual(INNER.known_name, direct.known_name)
        self.assertEqual(INNER.plain_name, "10.0.0.5")
        other = Target("10.0.0.5", 22, "app", None, Target("b2", 22, "ops"))
        self.assertNotEqual(INNER.known_name, other.known_name)
        self.assertNotIn(" ", INNER.known_name)

    def test_one_hop_only(self):
        chain = Target("c", 22, "u", None, INNER)
        with self.assertRaises(Invalid):
            ssh.ssh_argv(chain, Path("/k"))

    def test_sftp_and_copy_id_go_through_the_jump(self):
        self.assertIsNotNone(opt(ssh.sftp_argv(INNER, Path("/k")), "ProxyCommand"))
        argv = remote.copy_id_argv(INNER, Path("/k"), "/home/u/.ssh/k.pub")
        self.assertIsNotNone(opt(argv, "ProxyCommand"))
        self.assertEqual(opt(argv, "HostKeyAlias"), INNER.known_name)
        self.assertEqual(argv[-1], "app@10.0.0.5")

    def test_scan_via_jump_overrides_come_first(self):
        seen = {}

        def fake(argv, timeout, stdin=None):
            seen["argv"] = argv
            scratch = Path(opt(argv, "UserKnownHostsFile"))
            scratch.write_text(f"{INNER.known_name} ssh-ed25519 AAAAC3Nza\n")
            return Result(argv, 255, "", "Permission denied (none).", 0.2)

        with mock.patch.object(ssh, "run", side_effect=fake):
            lines, res = ssh.scan(INNER, Path("/data/known_hosts"))
        argv = seen["argv"]
        self.assertEqual(opt(argv, "StrictHostKeyChecking"), "accept-new")
        self.assertEqual(opt(argv, "PreferredAuthentications"), "none")
        self.assertNotEqual(opt(argv, "UserKnownHostsFile"), "/data/known_hosts")
        self.assertIn("UserKnownHostsFile=/data/known_hosts", opt(argv, "ProxyCommand"))
        self.assertEqual(lines, [f"{INNER.known_name} ssh-ed25519 AAAAC3Nza"])
        self.assertFalse(Path(opt(argv, "UserKnownHostsFile")).exists())   # scratch removed

    def test_trust_stores_under_the_route_name(self):
        known = Path(tempfile.mkdtemp()) / "known_hosts"
        ssh.trust(known, INNER, [f"{INNER.known_name} ssh-ed25519 AAAA"])
        self.assertIn(INNER.known_name, known.read_text())
        with self.assertRaises(Invalid):     # a line for the bare address is not this route
            ssh.trust(known, INNER, ["10.0.0.5 ssh-ed25519 BBBB"])


class Migration(unittest.TestCase):
    def test_old_database_keeps_rows_and_gains_routes(self):
        path = Path(tempfile.mkdtemp()) / "tac.sqlite3"
        con = sqlite3.connect(path)
        con.executescript("""
            create table hosts(id integer primary key, name text not null, host text not null, port integer not null,
              user text not null, key text, note text default '', created text not null, unique(host, port, user));
            create table checks(id integer primary key, host_id integer not null references hosts(id) on delete cascade,
              at text not null, outcome text not null, seconds real, detail text);
            create table transfers(id integer primary key, host_id integer not null references hosts(id) on delete cascade,
              direction text not null, local text not null, remote text not null, size integer, done integer default 0,
              state text not null, attempts integer default 0, local_sha text, remote_sha text,
              created text not null, updated text not null, message text default '');
            insert into hosts values(1,'b','bastion',22,'ops',null,'','t');
            insert into hosts values(2,'app','10.0.0.5',22,'app',null,'','t');
            insert into checks values(1,2,'t','ok',0.1,'');
            insert into transfers(id,host_id,direction,local,remote,size,state,created,updated)
              values(1,2,'upload','/x','/r',1,'verified','t','t');
        """)
        con.commit()
        con.close()
        store = Store(path)
        self.assertEqual(len(store.checks(2)), 1)
        self.assertEqual(store.transfer(1)["kind"], "file")
        self.assertIsNone(store.host(2)["jump_id"])
        # The same address behind the jump is a different target now.
        hid = store.add_host(name="app via b", host="10.0.0.5", port=22, user="app", jump_id=1)
        self.assertEqual(store.target(store.host(hid)).jump.host, "bastion")
        with self.assertRaises(Invalid):
            store.add_host(name="dup", host="10.0.0.5", port=22, user="app", jump_id=1)
        with self.assertRaises(Invalid):
            store.add_host(name="dup2", host="10.0.0.5", port=22, user="app")
        Store(path)  # migrating twice is harmless
        self.assertEqual(len(Store(path).hosts()), 3)


class ConfigImport(unittest.TestCase):
    def test_proxyjump(self):
        home = Path(tempfile.mkdtemp())
        (home / ".ssh").mkdir()
        (home / ".ssh/config").write_text(
            "Host bastion\n  HostName 192.0.2.1\n  User ops\n"
            "Host app\n  HostName 10.0.0.5\n  User app\n  ProxyJump bastion\n"
            "Host db\n  HostName 10.0.0.6\n  User app\n  ProxyJump ops@192.0.2.1:22,other\n")
        items = {i["name"]: i for i in remote.import_config(home)}
        self.assertEqual(items["app"]["jump"], "bastion")
        self.assertIsNone(items["bastion"]["jump"])
        self.assertIsNone(items["db"]["jump"])
        self.assertIn("ProxyJump", items["db"]["jump_note"])


class FolderPlan(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()) / "photos"
        (self.root / "2024/여름").mkdir(parents=True)
        (self.root / "empty").mkdir()
        (self.root / "a.jpg").write_bytes(b"a" * 10)
        (self.root / "2024/여름/b c.jpg").write_bytes(b"b" * 20)
        (self.root / "link").symlink_to("/etc/hostname")

    def test_local_tree_skips_links(self):
        tree = local_tree(self.root)
        self.assertEqual(tree.files, {"a.jpg": 10, "2024/여름/b c.jpg": 20})
        self.assertEqual(tree.dirs, ["2024", "2024/여름", "empty"])
        self.assertEqual(tree.skipped, ["link"])
        self.assertEqual(tree.size, 30)

    def test_unsafe_names_are_refused(self):
        (self.root / 'bad"name').write_text("x")
        with self.assertRaises(Invalid):
            local_tree(self.root)

    def test_plan_new_resume_skip(self):
        src = Tree(["d"], {"a": 10, "d/b": 20, "c": 5})
        script, counts = plan_folder("upload", "/l/f", "/r/f", src, {"a": 10, "d/b": 7, "c": 9}, fresh=False)
        lines = script.splitlines()
        self.assertEqual(lines[:2], ['-mkdir "/r/f"', '-mkdir "/r/f/d"'])
        self.assertIn('put "/l/f/c" "/r/f/c"', lines)            # larger on the far side: send again
        self.assertIn('put -a "/l/f/d/b" "/r/f/d/b"', lines)     # partial: continue
        self.assertFalse(any('"/l/f/a"' in l for l in lines))    # complete: skipped
        self.assertEqual(counts, {"new": 1, "resume": 1, "skip": 1})

    def test_fresh_run_sends_everything(self):
        src = Tree([], {"a": 10})
        script, counts = plan_folder("download", "/l/f", "/r/f", src, {"a": 10}, fresh=True)
        self.assertEqual(script, 'get "/r/f/a" "/l/f/a"\n')
        self.assertEqual(counts["new"], 1)

    def test_remote_tree_parses_and_reports_unreachable(self):
        out = "d\t0\t2024\0f\t20\t2024/b c.jpg\0o\t0\tsock\0"
        with mock.patch.object(ssh, "run", return_value=Result([], 0, out, "", 0.1)):
            tree = transfer.remote_tree(INNER, Path("/k"), "/r/photos")
        self.assertEqual((tree.dirs, tree.files, tree.skipped), (["2024"], {"2024/b c.jpg": 20}, ["sock"]))
        with mock.patch.object(ssh, "run", return_value=Result([], 3, "", "", 0.1)):
            self.assertIsNone(transfer.remote_tree(INNER, Path("/k"), "/nope"))
        with mock.patch.object(ssh, "run", return_value=Result([], 255, "", "Connection refused", 0.1)):
            with self.assertRaises(Invalid):
                transfer.remote_tree(INNER, Path("/k"), "/r")


class FolderVerify(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = Store(self.dir / "t.sqlite3")
        self.hid = self.store.add_host(name="h", host="h", port=22, user="u")
        self.m = Manager(self.store, self.dir / "k", self.dir, self.dir / "data")
        self.local = self.m.downloads() / "1-f"
        (self.local / "s").mkdir(parents=True)
        (self.local / "a").write_bytes(b"A")
        (self.local / "s/b").write_bytes(b"B")
        self.tid = self.store.add_transfer(host_id=self.hid, direction="download", local=str(self.local),
                                           remote="/r/f", size=2, kind="folder")

    def sums(self, data):
        return mock.patch.object(transfer, "remote_sums", return_value=(data, Result(["ssh"], 0, "", "", 0.1)))

    def test_all_equal(self):
        good = transfer.local_sums(self.local, ["a", "s/b"])
        with self.sums(good):
            self.assertEqual(self.m.verify(self.tid), "verified")
        row = self.store.transfer(self.tid)
        self.assertEqual(row["local_sha"], row["remote_sha"])
        self.assertIn("2개", row["message"])

    def test_difference_is_named(self):
        bad = dict(transfer.local_sums(self.local, ["a", "s/b"]), **{"s/b": "0" * 64})
        with self.sums(bad):
            self.assertEqual(self.m.verify(self.tid), "mismatch")
        self.assertIn("s/b", self.store.transfer(self.tid)["message"])

    def test_mismatch_folder_is_sent_again_in_full(self):
        self.store.update_transfer(self.tid, state="mismatch")
        seen = {}
        with mock.patch.object(Manager, "_wait", lambda self, tid, row, t, argv, resume, host: seen.update(resume=resume)):
            self.m.start(self.tid, resume=True)
        self.assertEqual(seen["resume"], False)


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "home").mkdir()
        self.app = create_app({"DATA_DIR": self.dir / "data", "HOME": self.dir / "home", "LAUNCH_TOKEN": "tok", "TERMINAL": False})
        self.c = self.app.test_client()
        self.c.get("/enter/tok")
        with self.c.session_transaction() as s:
            self.csrf = s["csrf"]
        x = self.app.extensions["tac"]
        self.store, self.known, self.manager = x["store"], x["known"], x["manager"]
        self.jump = self.store.add_host(name="bastion", host="127.0.0.1", port=1, user="ops")

    def post(self, url, **data):
        return self.c.post(url, data={"csrf": self.csrf, **data}, follow_redirects=True)

    def test_register_behind_jump_and_rules(self):
        page = self.post("/hosts/new", name="app", host="10.0.0.5", port="22", user="app", jump_id=str(self.jump)).get_data(as_text=True)
        self.assertIn("bastion</a> 경유", page)
        app = self.store.find_host("10.0.0.5", 22, "app", self.jump)
        # A target behind a jump cannot itself be a jump.
        page = self.post("/hosts/new", name="x", host="10.0.0.6", port="22", user="app", jump_id=str(app["id"])).get_data(as_text=True)
        self.assertIn('class="flash error"', page)
        # The jump's host key is required before anything goes through it.
        page = self.post(f"/hosts/{app['id']}/scan").get_data(as_text=True)
        self.assertIn("경유 호스트 ‘bastion’의 호스트 키를 먼저", page)
        page = self.post(f"/hosts/{app['id']}/check").get_data(as_text=True)
        self.assertIn("먼저 확인하고 등록", page)
        # A jump in use cannot be deleted, nor given a jump of its own.
        page = self.post(f"/hosts/{self.jump}/delete").get_data(as_text=True)
        self.assertIn("경유하는 대상이 있어 삭제할 수 없습니다", page)
        other = self.store.add_host(name="b2", host="127.0.0.2", port=1, user="ops")
        page = self.post(f"/hosts/{self.jump}/edit", jump_id=str(other)).get_data(as_text=True)
        self.assertIn("경유 호스트로 쓰이고 있어", page)

    def test_changing_route_forgets_old_host_key(self):
        hid = self.store.add_host(name="app", host="10.0.0.5", port=22, user="app")
        ssh.trust(self.known, self.store.target(self.store.host(hid)), ["10.0.0.5 ssh-ed25519 AAAA"])
        self.post(f"/hosts/{hid}/edit", jump_id=str(self.jump))
        self.assertEqual(self.store.host(hid)["jump_id"], self.jump)
        self.assertNotIn("10.0.0.5 ssh-ed25519", self.known.read_text())

    def test_quick_connect_with_jump(self):
        r = self.c.post("/connect", data={"csrf": self.csrf, "address": "app@10.0.0.5", "jump_id": str(self.jump)})
        self.assertTrue(r.location.startswith("/hosts/"))
        h = self.store.find_host("10.0.0.5", 22, "app", self.jump)
        self.assertIn("bastion 경유", h["name"])

    def test_folder_upload_rebuilds_tree(self):
        files = [(io.BytesIO(b"A"), "a.txt"), (io.BytesIO(b"B"), "b.txt")]
        started = []
        with mock.patch.object(transfer, "remote_stat", return_value=None), \
                mock.patch.object(Manager, "start", lambda self, tid, **k: started.append(tid)):
            r = self.c.post(f"/hosts/{self.jump}/files/putdir", content_type="multipart/form-data",
                            headers={"X-Requested-With": "tac"},
                            data={"csrf": self.csrf, "cwd": "/srv", "rel": ["photos/a.txt", "photos/2024/b.txt"],
                                  "file": files})
        self.assertEqual(r.status_code, 200)
        row = self.store.transfer(started[0])
        self.assertEqual((row["kind"], row["remote"], row["size"]), ("folder", "/srv/photos", 2))
        self.assertEqual((Path(row["local"]) / "2024/b.txt").read_bytes(), b"B")

    def test_folder_upload_rejects_escape(self):
        before = set(self.manager.uploads().iterdir())
        for rel in ("photos/../../x", "a.txt", "photos/q\"x"):
            r = self.c.post(f"/hosts/{self.jump}/files/putdir", content_type="multipart/form-data",
                            data={"csrf": self.csrf, "cwd": "/srv", "rel": [rel], "file": [(io.BytesIO(b"x"), "x")]},
                            follow_redirects=True)
            self.assertIn('class="flash error"', r.get_data(as_text=True), rel)
        self.assertEqual(set(self.manager.uploads().iterdir()), before)
        self.assertEqual(self.store.transfers(), [])

    def test_verified_folder_downloads_as_zip(self):
        dest = self.manager.downloads() / f"{self.jump}-photos"
        (dest / "2024").mkdir(parents=True)
        (dest / "2024/b.txt").write_text("B")
        tid = self.store.add_transfer(host_id=self.jump, direction="download", local=str(dest), remote="/srv/photos",
                                      size=1, kind="folder")
        self.assertEqual(self.c.get(f"/transfers/{tid}/file").status_code, 404)
        self.store.update_transfer(tid, state="verified")
        r = self.c.get(f"/transfers/{tid}/file")
        self.assertIn("photos.zip", r.headers["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            self.assertEqual(z.read("photos/2024/b.txt"), b"B")


if __name__ == "__main__":
    unittest.main()
