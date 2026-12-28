"""Offline tests: validation, argv construction, classification, host keys, store, transfer guards."""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tac.core import ssh, transfer
from tac.core.ssh import Invalid, Target
from tac.core.store import Store


class Share(unittest.TestCase):
    def test_list_for_plac_follows_every_change(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "tac.sqlite3")
            file = Path(d) / "servers.json"
            read = lambda: json.loads(file.read_text())["servers"]
            self.assertEqual(read(), [])
            gate = st.add_host(name="gate", host="192.0.2.1", port=22, user="ops", key="/home/x/.ssh/id")
            inner = st.add_host(name="db", host="10.0.0.5", port=2222, user="ops", jump_id=gate)
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(read()[1], {"id": inner, "name": "db", "host": "10.0.0.5", "port": 2222, "user": "ops", "key": None,
                                         "jump": gate, "alias": "tac-via-192.0.2.1-22-10.0.0.5-2222"})
            st.update_host(gate, name="gate-2")
            self.assertEqual(read()[0]["name"], "gate-2")
            st.delete_host(inner)
            self.assertEqual([s["name"] for s in read()], ["gate-2"])
            self.assertEqual([p.name for p in Path(d).glob("servers.*")], ["servers.json"])


class Validation(unittest.TestCase):
    def test_hosts(self):
        self.assertEqual(ssh.check_host(" Example.COM "), "example.com")
        self.assertEqual(ssh.check_host("192.0.2.10"), "192.0.2.10")
        self.assertEqual(ssh.check_host("2001:db8::1"), "2001:db8::1")
        for bad in ["", "-oProxyCommand=x", "a b", "host;rm", "999.1.1.1", "a" * 300, "exa_mple.com"]:
            with self.assertRaises(Invalid, msg=bad):
                ssh.check_host(bad)

    def test_port_user_name(self):
        self.assertEqual(ssh.check_port("2222"), 2222)
        for bad in ["0", "65536", "x", ""]:
            with self.assertRaises(Invalid):
                ssh.check_port(bad)
        self.assertEqual(ssh.check_user("deploy-01"), "deploy-01")
        for bad in ["Root", "-l", "a b", "x" * 40, "user;id"]:
            with self.assertRaises(Invalid):
                ssh.check_user(bad)
        with self.assertRaises(Invalid):
            ssh.check_name("bad\nname")

    def test_key_file_rules(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            key = home / ".ssh" / "id"
            key.parent.mkdir()
            key.write_text("k")
            os.chmod(key, 0o644)
            with self.assertRaisesRegex(Invalid, "권한"):
                ssh.check_key(str(key), home)
            os.chmod(key, 0o600)
            self.assertEqual(ssh.check_key(str(key), home), str(key.resolve()))
            self.assertIsNone(ssh.check_key("  ", home))
            with self.assertRaisesRegex(Invalid, "홈"):
                ssh.check_key("/etc/hostname", home)
            with self.assertRaises(Invalid):
                ssh.check_key("relative/key", home)


class Argv(unittest.TestCase):
    def test_ssh_options_are_strict_and_isolated(self):
        t = Target("192.0.2.5", 2222, "ops", "/home/u/.ssh/id")
        argv = ssh.ssh_argv(t, Path("/data/known"), ["true"])
        s = " ".join(argv)
        for want in ["-F /dev/null", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/data/known",
                     "GlobalKnownHostsFile=/dev/null", "ForwardAgent=no", "BatchMode=yes", "IdentitiesOnly=yes"]:
            self.assertIn(want, s)
        self.assertEqual(argv[-3:], ["--", "192.0.2.5", "true"])
        self.assertIn("-l", argv)

    def test_remote_words_are_quoted_for_the_remote_shell(self):
        argv = ssh.ssh_argv(Target("h", 22, "u"), Path("k"), ["stat", "-c", "%s", "--", "a b;$(id).txt"])
        self.assertEqual(shlex.split(argv[-1]), ["stat", "-c", "%s", "--", "a b;$(id).txt"])

    def test_sftp_and_known_name(self):
        argv = ssh.sftp_argv(Target("2001:db8::1", 2200, "u"), Path("k"), 800)
        self.assertEqual(argv[-1], "u@[2001:db8::1]")
        self.assertIn("-P", argv) and self.assertIn("2200", argv)
        self.assertEqual(argv[argv.index("-l") + 1], "800")
        self.assertEqual(Target("h", 22, "u").known_name, "h")
        self.assertEqual(Target("h", 2222, "u").known_name, "[h]:2222")

    def test_env_has_no_agent(self):
        with patch.dict(os.environ, {"SSH_AUTH_SOCK": "/tmp/agent", "PATH": "/usr/bin"}):
            env = ssh.clean_env()
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertEqual(env["LC_ALL"], "C")


class Classify(unittest.TestCase):
    CASES = {
        "ok": (0, ""),
        "hostkey_unknown": (255, "No ED25519 host key is known for [127.0.0.1]:2222 and you have requested strict checking.\nHost key verification failed."),
        "hostkey_changed": (255, "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed."),
        "auth": (255, "ops@192.0.2.5: Permission denied (publickey)."),
        "refused": (255, "ssh: connect to host 127.0.0.1 port 25499: Connection refused"),
        "timeout": (255, "ssh: connect to host 192.0.2.1 port 22: Connection timed out"),
        "dns": (255, "ssh: Could not resolve hostname no.invalid: Name or service not known"),
        "unreachable": (255, "ssh: connect to host 10.0.0.1 port 22: No route to host"),
        "closed": (255, "kex_exchange_identification: Connection closed by remote host"),
        "error": (1, "something else"),
    }

    def test_all_outcomes(self):
        for want, (code, err) in self.CASES.items():
            self.assertEqual(ssh.classify(code, err), want, want)
        self.assertEqual(ssh.classify(None, ""), "timeout")
        # remote_exit comes only from an interactive session (terminal.Session.outcome).
        self.assertEqual(set(self.CASES) | {"remote_exit"}, set(ssh.OUTCOMES))


class HostKeys(unittest.TestCase):
    LINE = "[h]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

    def test_trust_replaces_only_this_target(self):
        with tempfile.TemporaryDirectory() as d:
            k = Path(d) / "known_hosts"
            k.write_text("other ssh-ed25519 AAAA\n[h]:2222 ssh-rsa OLD\n")
            ssh.trust(k, Target("h", 2222, "u"), [self.LINE])
            lines = k.read_text().splitlines()
            self.assertEqual(lines, ["other ssh-ed25519 AAAA", self.LINE])
            self.assertEqual(oct(k.stat().st_mode & 0o777), "0o600")
            self.assertEqual(ssh.known(k, Target("h", 2222, "u"))[0][0], "ssh-ed25519")
            with self.assertRaises(Invalid):
                ssh.trust(k, Target("x", 22, "u"), [self.LINE])
            ssh.forget(k, Target("h", 2222, "u"))
            self.assertEqual(k.read_text(), "other ssh-ed25519 AAAA\n")

    def test_fingerprint(self):
        prints = ssh.fingerprints([self.LINE])
        self.assertEqual(prints[0][0], "ssh-ed25519")
        self.assertTrue(prints[0][1].startswith("SHA256:"))


class Transfers(unittest.TestCase):
    def test_remote_and_local_guards(self):
        for bad in ["", "a\nput /etc/passwd x", 'x"y', "a*", "dir/", "a\\b"]:
            with self.assertRaises(Invalid, msg=repr(bad)):
                transfer.check_remote(bad)
        self.assertEqual(transfer.check_remote(" up/ok file.zip "), "up/ok file.zip")
        with tempfile.TemporaryDirectory() as d:
            home, data = Path(d), Path(d) / ".local/state/tac"
            data.mkdir(parents=True)
            f = home / "a.txt"
            f.write_text("x")
            self.assertEqual(transfer.check_local(str(f), home, data), f.resolve())
            (data / "tac.sqlite3").write_text("db")
            for bad in [str(data / "tac.sqlite3"), "/etc/hostname", str(home), "rel.txt", str(home / "missing")]:
                with self.assertRaises(Invalid, msg=bad):
                    transfer.check_local(bad, home, data)
            link = home / "link"
            link.symlink_to("/etc/hostname")
            with self.assertRaises(Invalid):
                transfer.check_local(str(link), home, data)

    def test_batch_commands(self):
        self.assertEqual(transfer.batch("upload", "/h/a b", "r/a b", False), 'put "/h/a b" "r/a b"\n')
        self.assertEqual(transfer.batch("download", "/d/x", "x", True), 'get -a "x" "/d/x"\n')


class StoreTest(unittest.TestCase):
    def test_profiles_checks_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "s" / "tac.sqlite3")
            hid = st.add_host(name="a", host="h", port=22, user="u", key=None)
            with self.assertRaises(Invalid):
                st.add_host(name="b", host="h", port=22, user="u", key=None)
            st.add_check(hid, "auth", 0.5, "Permission denied")
            self.assertEqual(st.hosts()[0]["last_outcome"], "auth")
            self.assertEqual(oct((Path(d) / "s").stat().st_mode & 0o777), "0o700")
            self.assertEqual(oct((Path(d) / "s/tac.sqlite3").stat().st_mode & 0o777), "0o600")
            st.delete_host(hid)
            self.assertEqual(st.checks(hid), [])



class TiedProcess(unittest.TestCase):
    @unittest.skipUnless(shutil.which("setpriv"), "setpriv가 없는 환경")
    def test_child_ends_when_tac_is_killed(self):
        code = ("import subprocess, time; from tac.core.transfer import tied; "
                "print(subprocess.Popen(tied(['sleep', '30'])).pid, flush=True); time.sleep(30)")
        tac = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        child = int(tac.stdout.readline())
        time.sleep(0.3)
        tac.send_signal(signal.SIGKILL)
        tac.wait(5)
        tac.stdout.close()

        def gone():
            try:
                return Path(f"/proc/{child}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
            except OSError:
                return True
        until = time.monotonic() + 3
        while not gone() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(gone(), "전송 프로세스가 남아 있다")

    def test_without_setpriv_runs_as_is(self):
        with patch("tac.core.transfer.shutil.which", return_value=None):
            self.assertEqual(transfer.tied(["sftp"]), ["sftp"])


if __name__ == "__main__":
    unittest.main()
