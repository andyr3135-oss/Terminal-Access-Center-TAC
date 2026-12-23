"""Remote directory listing, quick-connect parsing, ~/.ssh helpers.

Everything here is argv-only. The remote listing runs one fixed sh script
whose only variable input is passed as a positional argument ("$1"), so a
path can never become remote shell syntax.
"""
from __future__ import annotations

import getpass
import os
import posixpath
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from . import ssh
from .ssh import Invalid, Target

# cd into $1 (empty = remote home), print the absolute path, then one
# NUL-terminated record per entry: type, target type, size, mtime, mode, name.
LIST_SCRIPT = ('cd -- "${1:-$HOME}" 2>/dev/null || exit 3; pwd; '
               'find . -mindepth 1 -maxdepth 1 -printf "%y\\t%Y\\t%s\\t%T@\\t%m\\t%f\\0" 2>/dev/null || exit 4')
LIST_LIMIT = 2000


@dataclass
class Entry:
    name: str
    kind: str       # dir, file, link, other
    size: int
    mtime: float
    mode: str
    link: bool

    @property
    def safe(self) -> bool:
        """sftp batch quoting cannot express these characters."""
        from .transfer import UNSAFE
        return not UNSAFE.search(self.name)


def listdir(target: Target, known: Path, path: str = "") -> tuple[str, list[Entry], ssh.Result, bool]:
    path = (path or "").strip()
    if len(path) > 1024 or "\0" in path or "\n" in path:
        raise Invalid("원격 경로가 올바르지 않습니다.")
    if path == "~" or path.startswith("~/"):
        path = path[2:]     # ssh starts in the remote home
    res = ssh.run(ssh.ssh_argv(target, known, ["sh", "-c", LIST_SCRIPT, "sh", path], mux=True), timeout=20,
                  limit=ssh.LISTING_LIMIT)
    if res.code == 3:
        raise Invalid("그 폴더로 들어갈 수 없습니다. 폴더가 없거나 권한이 없습니다.")
    if res.code == 4:
        raise Invalid("원격 서버에 GNU find가 없어 목록을 읽지 못했습니다. Linux 서버에서 사용할 수 있습니다.")
    if res.code != 0:
        title, text = ssh.OUTCOMES[res.outcome]
        raise Invalid(f"{title} · {text}")
    cwd, _, rest = res.stdout.partition("\n")
    entries = []
    records = rest.split("\0")
    if res.cut:
        records.pop()   # the last name may be incomplete
    for rec in records:
        bits = rec.split("\t", 5)
        if len(bits) != 6:
            continue
        y, Y, size, mtime, mode, name = bits
        link = y == "l"
        kind = {"d": "dir", "f": "file"}.get(Y if link else y, "other")
        try:
            entries.append(Entry(name, kind, int(size), float(mtime), mode, link))
        except ValueError:
            continue
    entries.sort(key=lambda e: (e.kind != "dir", e.name.startswith("."), e.name.lower()))
    truncated = res.cut or len(entries) > LIST_LIMIT
    return cwd.strip() or "/", entries[:LIST_LIMIT], res, truncated


def join(cwd: str, name: str) -> str:
    if "/" in name or name in ("", ".", ".."):
        raise Invalid("이름에 / 를 쓸 수 없습니다.")
    return posixpath.join(cwd, name)


def parent(cwd: str) -> str:
    return posixpath.dirname(cwd.rstrip("/")) or "/"


def crumbs(cwd: str) -> list[tuple[str, str]]:
    parts = [p for p in cwd.split("/") if p]
    out = [("/", "/")]
    for i, p in enumerate(parts):
        out.append((p, "/" + "/".join(parts[:i + 1])))
    return out


def mkdir(target: Target, known: Path, cwd: str, name: str) -> ssh.Result:
    return ssh.run(ssh.ssh_argv(target, known, ["mkdir", "--", child(cwd, name.strip())], mux=True), timeout=15)


def child(cwd: str, name: str) -> str:
    """Path of one entry of a listed folder. Quotes and spaces are fine here
    (every word is quoted for the remote shell); control characters are not."""
    if not cwd.startswith("/") or not name or len(name) > 255 or re.search("[\x00-\x1f\x7f\ufffd]", name):
        raise Invalid("이름에는 / 와 제어 문자를 쓸 수 없습니다.")
    return join(cwd, name)


RENAME_SCRIPT = 'if [ -e "$2" ] || [ -L "$2" ]; then exit 5; fi; mv -T -- "$1" "$2"'


def rename(target: Target, known: Path, cwd: str, name: str, new: str) -> ssh.Result:
    res = ssh.run(ssh.ssh_argv(target, known, ["sh", "-c", RENAME_SCRIPT, "tac", child(cwd, name), child(cwd, new.strip())],
                               mux=True), timeout=20)
    if res.code == 5:
        raise Invalid("같은 이름이 이미 있습니다.")
    return done(res, "이름을 바꾸지 못했습니다")


def delete(target: Target, known: Path, cwd: str, names: list[str]) -> ssh.Result:
    """Remove the picked entries and what is inside them. A link is removed
    itself, not followed, and other file systems mounted inside are left."""
    if not names:
        raise Invalid("지울 항목을 고르세요.")
    paths = [child(cwd, n) for n in names]
    return done(ssh.run(ssh.ssh_argv(target, known, ["rm", "-rf", "--one-file-system", "--", *paths], mux=True), timeout=120),
                "지우지 못한 항목이 있습니다")


def done(res: ssh.Result, failed: str) -> ssh.Result:
    if res.code is None or res.code == 255:
        title, text = ssh.OUTCOMES[res.outcome]
        raise Invalid(f"{failed}: {title} · {text}")
    if res.code != 0:
        raise Invalid(f"{failed}: " + (res.stderr.strip().splitlines() or ["권한을 확인하세요"])[-1][-200:])
    return res


# ---- quick connect ----------------------------------------------------------

QUICK = re.compile(r"^(?:ssh\s+)?(?:(?P<user>[^@\s]+)@)?(?P<host>\[[0-9A-Fa-f:.]+\]|[^:@\s\[\]]+)(?::(?P<port>\d{1,5}))?$")


def parse_quick(text: str) -> tuple[str, str, int]:
    """'user@host:port', 'host', '[::1]:2222' or 'ssh user@host' → (user, host, port)."""
    text = (text or "").strip()
    port_flag = re.search(r"\s-p\s*(\d{1,5})\b", text)
    if port_flag:
        text = (text[:port_flag.start()] + text[port_flag.end():]).strip()
    m = QUICK.match(text)
    if not m:
        raise Invalid("‘사용자@주소’ 또는 ‘사용자@주소:포트’ 형식으로 입력하세요. 예: ubuntu@192.168.0.10:22")
    host = m["host"].strip("[]")
    user = m["user"] or getpass.getuser()
    port = int(port_flag[1]) if port_flag else int(m["port"] or 22)
    return ssh.check_user(user), ssh.check_host(host), ssh.check_port(port)


# ---- ~/.ssh helpers -----------------------------------------------------------

def ssh_dir(home: Path) -> Path:
    return home / ".ssh"


def keys(home: Path) -> list[dict]:
    """Private keys in ~/.ssh that have a matching .pub; flags unusable ones."""
    out = []
    d = ssh_dir(home)
    if not d.is_dir():
        return out
    for pub in sorted(d.glob("*.pub")):
        priv = pub.with_suffix("")
        try:
            info = priv.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        kind = (pub.read_text(errors="replace").split() or ["?"])[0].replace("ssh-", "")
        problem = None
        if info.st_uid != os.getuid():
            problem = "다른 계정 소유"
        elif info.st_mode & 0o077:
            problem = "권한이 너무 넓음 (600 필요)"
        out.append({"path": str(priv), "name": priv.name, "kind": kind, "problem": problem})
    return out


def keygen_argv(path: Path) -> list[str]:
    return ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "tac", "-f", str(path)]


def new_key_path(home: Path) -> Path:
    d = ssh_dir(home)
    for i in range(1, 100):
        p = d / ("tac_ed25519" if i == 1 else f"tac_ed25519_{i}")
        if not p.exists() and not p.with_suffix(".pub").exists():
            return p
    raise Invalid("새 키 이름을 정할 수 없습니다. ~/.ssh 를 정리하세요.")


def make_key(home: Path) -> tuple[Path, ssh.Result]:
    d = ssh_dir(home)
    d.mkdir(mode=0o700, exist_ok=True)
    path = new_key_path(home)
    res = ssh.run(keygen_argv(path), timeout=20)
    if res.code != 0 or not path.exists():
        raise Invalid("키를 만들지 못했습니다: " + (res.stderr.strip()[-200:] or "ssh-keygen 오류"))
    os.chmod(path, 0o600)
    return path, res


def copy_id_argv(target: Target, known: Path, pub: str) -> list[str]:
    """ssh-copy-id asks for the account password once in the terminal."""
    return ["ssh-copy-id", "-i", pub, "-p", str(target.port), "-F", "/dev/null",
            "-o", "StrictHostKeyChecking=yes", "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", f"UserKnownHostsFile={known}", "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "ConnectTimeout=8", *jump_options(target, known), f"{target.user}@{target.host}"]


def safe_rel(rel: str) -> list[str]:
    """Parts of a browser-supplied relative path, each checked like a name."""
    from .transfer import UNSAFE
    parts = [p for p in (rel or "").replace("\\", "/").split("/") if p]
    if not parts or any(p in (".", "..") or UNSAFE.search(p) or len(p) > 255 for p in parts):
        raise Invalid(f"올릴 수 없는 이름이 있습니다: {rel[:80]} (따옴표·역슬래시·* ? [ ] 불가)")
    return parts


def jump_options(target: Target, known: Path) -> list[str]:
    if not target.jump:
        return []
    return ["-o", f"HostKeyAlias={target.known_name}", "-o", f"ProxyCommand={ssh.proxy_command(target, known)}"]


def import_config(home: Path) -> list[dict]:
    """Concrete Host blocks of ~/.ssh/config (no wildcards, no Match)."""
    path = ssh_dir(home) / "config"
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    return parse_config(text, home)


def parse_config(text: str, home: Path) -> list[dict]:
    from .sessions import group_name
    blocks, cur, group = [], None, ""
    for raw in text.splitlines():
        mark = re.match(r"#\s*TAC-Group:\s*(.+)", raw)    # written by TAC's own export
        if mark:
            group = mark[1].strip()[:40]
            continue
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        key, _, val = line.replace("=", " ", 1).partition(" ")
        key, val = key.lower(), val.strip().strip('"')
        if key in ("host", "match"):
            cur = None
            if key == "host":
                for alias in val.split():
                    if not re.search(r"[*?!]", alias):
                        cur = {"alias": alias, "host": alias, "user": None, "port": 22, "key": None, "jump": None,
                               "grp": group}
                        blocks.append(cur)
                        break
            group = ""
            continue
        if cur is None:
            continue
        if key == "hostname":
            cur["host"] = val
        elif key == "user":
            cur["user"] = val
        elif key == "port":
            cur["port"] = val
        elif key == "proxyjump" and val.lower() != "none":
            cur["jump"] = val
        elif key == "identityfile" and not cur["key"]:
            val = val.replace("%d", str(home))
            cur["key"] = str(home / val[2:]) if val.startswith("~/") else val
    out = []
    for b in blocks:
        try:
            item = {"name": ssh.check_name(b["alias"]), "host": ssh.check_host(b["host"]),
                    "port": ssh.check_port(b["port"]), "user": ssh.check_user(b["user"] or getpass.getuser()), "grp": group_name(b["grp"])}
        except Invalid:
            continue
        try:
            item["key"] = ssh.check_key(b["key"], home) if b["key"] else None
            item["key_note"] = None
        except Invalid as e:
            item["key"], item["key_note"] = None, str(e)
        # Only a single hop that names another Host block can be linked; a
        # user@host or a chain is shown as a note instead.
        item["jump"], item["jump_note"] = None, None
        if b["jump"]:
            if re.fullmatch(r"[\w.-]+", b["jump"]):
                item["jump"] = b["jump"]
            else:
                item["jump_note"] = f"ProxyJump {b['jump']} 는 직접 연결할 수 없습니다. 등록 후 경유 호스트를 고르세요."
        out.append(item)
    return out


def local_known(home: Path, target: Target, scanned: list[str]) -> str:
    """Compare a fresh scan with this PC's own ~/.ssh/known_hosts.

    'match'   – the user's ssh already trusted one of these exact keys
    'differ'  – the user's ssh knows this host with other keys
    'none'    – no earlier record
    """
    path = ssh_dir(home) / "known_hosts"
    if not path.exists():
        return "none"
    res = ssh.run(["ssh-keygen", "-F", target.plain_name, "-f", str(path)], timeout=5)
    mine = {tuple(l.split()[1:3]) for l in res.stdout.splitlines() if l and not l.startswith("#") and len(l.split()) >= 3}
    if not mine:
        return "none"
    fresh = {tuple(l.split()[1:3]) for l in scanned if len(l.split()) >= 3}
    return "match" if mine & fresh else "differ"
