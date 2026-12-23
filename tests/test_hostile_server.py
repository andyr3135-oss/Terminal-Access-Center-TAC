"""A server that lies about its file names, and folders larger than one screen of output.

No network: the "server" is this PC's own sh and sftp-server on temporary folders.
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tac.core import remote, ssh, transfer
from tac.core.ssh import Invalid, Result, Target
from tac.core.store import Store
from tac.core.transfer import Manager

SERVER = next((p for p in ("/usr/lib/openssh/sftp-server", "/usr/libexec/openssh/sftp-server") if os.path.exists(p)), None)
HOST = Target("h", 22, "u")


def local_ssh():
    """Run the remote command here instead of on a server."""
    return mock.patch.object(ssh, "ssh_argv", lambda target, known, remote=None, **k: list(remote))


class Hostile(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tac-test-"))
        self.store = Store(self.dir / "data/t.sqlite3")
        self.m = Manager(self.store, self.dir / "k", self.dir, self.dir / "data")
        self.host = self.store.host(self.store.add_host(name="h", host="h", port=22, user="u"))

    def folder_run(self, second):
        """The first list is harmless; the list read when the run starts is not."""
        lists = iter(["f\t3\tok.txt\0", second])
        with mock.patch.object(ssh, "run", lambda *a, **k: Result([], 0, next(lists), "", 0.0)), \
                mock.patch.object(ssh, "sftp_argv", return_value=["false"]):
            with mock.patch.object(transfer, "remote_stat", return_value=("dir", 0)):
                tid = self.m.create(self.host, "download", "", "/srv/x")
            self.m.start(tid)
            end = time.monotonic() + 5
            while self.m.running(tid) and time.monotonic() < end:
                time.sleep(0.01)
            time.sleep(0.05)
        return self.store.transfer(tid)

    def test_changed_list_cannot_add_commands(self):
        mark = self.dir / "ran"
        row = self.folder_run(f'f\t3\ta" "b"\n!touch {mark}\n-get "x\0')
        self.assertEqual(row["state"], "failed")
        self.assertIn("전송 준비 실패", row["message"])
        self.assertFalse(mark.exists())

    def test_changed_list_cannot_leave_the_folder(self):
        for name in ("../../../pwned", "a/../../pwned", "/abs", "a//b"):
            for kind in "fd":
                row = self.folder_run(f"{kind}\t3\t{name}\0f\t3\tok.txt\0")
                self.assertEqual(row["state"], "failed", name)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["data", "mux"])

    def test_batch_line_refuses_quotes_and_breaks(self):
        for bad in ('a"b', "a\nb", "a\ufffd"):
            with self.assertRaises(Invalid):
                transfer.batch("download", "/l/f", "/r/" + bad, False)

    def test_odd_names_on_the_receiving_side_do_not_block_an_upload(self):
        with mock.patch.object(ssh, "run", return_value=Result([], 0, 'f\t1\tq"uote\0f\tx\tbad\0', "", 0.0)):
            tree = transfer.remote_tree(HOST, Path("/k"), "/r")
        self.assertEqual((tree.files, tree.skipped), ({'q"uote': 1}, ["bad"]))


class Large(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="tac-test-"))
        self.src = self.dir / "srv/many"
        self.src.mkdir(parents=True)
        self.n = 1500
        for i in range(self.n):
            (self.src / f"measurement-with-a-long-file-name-{i:05}.txt").write_text(str(i))

    def test_lists_are_complete(self):
        with local_ssh():
            self.assertEqual(len(transfer.remote_tree(HOST, Path("/k"), str(self.src)).files), self.n)
            self.assertEqual(len(transfer.remote_sums(HOST, Path("/k"), str(self.src))[0]), self.n)
            _, entries, _, truncated = remote.listdir(HOST, Path("/k"), str(self.src))
        self.assertEqual((len(entries), truncated), (self.n, False))

    def test_a_cut_list_is_reported(self):
        with local_ssh(), mock.patch.object(ssh, "LISTING_LIMIT", 4096):
            with self.assertRaises(Invalid):
                transfer.remote_tree(HOST, Path("/k"), str(self.src))
            self.assertIsNone(transfer.remote_sums(HOST, Path("/k"), str(self.src))[0])
            _, entries, _, truncated = remote.listdir(HOST, Path("/k"), str(self.src))
        self.assertTrue(truncated)
        self.assertTrue(all(e.name.endswith(".txt") for e in entries))

    @unittest.skipUnless(SERVER, "sftp-server not installed")
    def test_download_is_verified(self):
        store = Store(self.dir / "data/t.sqlite3")
        m = Manager(store, self.dir / "k", self.dir, self.dir / "data")
        host = store.host(store.add_host(name="h", host="h", port=22, user="u"))
        with local_ssh(), mock.patch.object(ssh, "sftp_argv", return_value=["sftp", "-q", "-D", SERVER, "-b", "-"]):
            tid = m.create(host, "download", "", str(self.src))
            m.start(tid)
            end = time.monotonic() + 40
            while store.transfer(tid)["state"] in ("ready", "running", "verifying") and time.monotonic() < end:
                time.sleep(0.05)
        row = store.transfer(tid)
        self.assertEqual(row["state"], "verified", row["message"])
        self.assertIn(f"{self.n}개", row["message"])


class Encoding(unittest.TestCase):
    def test_name_that_is_not_utf8(self):
        d = tempfile.mkdtemp(prefix="tac-test-")
        Path(os.fsdecode(os.path.join(os.fsencode(d), b"\xb0\xa1.txt"))).write_text("x")   # EUC-KR
        (Path(d) / "ok.txt").write_text("x")
        with local_ssh():
            _, entries, _, _ = remote.listdir(HOST, Path("/k"), d)
        self.assertEqual({e.name.endswith("ok.txt"): e.safe for e in entries}, {True: True, False: False})


if __name__ == "__main__":
    unittest.main()
