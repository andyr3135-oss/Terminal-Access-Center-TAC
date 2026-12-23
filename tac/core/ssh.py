"""OpenSSH argv builders, input validation and outcome classification.

TAC never builds a local shell command line: every call is an argv list for
ssh, sftp, ssh-keyscan or ssh-keygen. Host keys live in TAC's own
known_hosts file and are always checked strictly; a new key is added only
after the user confirms the fingerprint that was shown.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HOSTNAME = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")
USER = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,40}$")
TIMEOUT = 8          # ConnectTimeout for checks, seconds
OUTPUT_LIMIT = 64 * 1024
LISTING_LIMIT = 8 << 20   # file lists and hash lists: 5000 files need far more than 64 KiB


class Invalid(ValueError):
    """A field failed validation; message is user-facing Korean text."""


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    user: str
    key: str | None = None
    jump: "Target | None" = None   # one hop: ssh -W through this host

    @property
    def label(self) -> str:
        return f"{self.user}@{self.host}:{self.port}"

    @property
    def route(self) -> str:
        return f"{self.label} · 경유 {self.jump.label}" if self.jump else self.label

    @property
    def plain_name(self) -> str:
        """The name ssh itself would use in known_hosts."""
        return self.host if self.port == 22 else f"[{self.host}]:{self.port}"

    @property
    def known_name(self) -> str:
        """Name of this target's entries in TAC's known_hosts. Behind a jump
        host the address is often private (10.0.0.5) and may exist in several
        networks, so the entry is keyed by the route instead."""
        if not self.jump:
            return self.plain_name
        safe = lambda v: str(v).replace(":", "_")
        return f"tac-via-{safe(self.jump.host)}-{self.jump.port}-{safe(self.host)}-{self.port}"


def check_host(value: str) -> str:
    value = (value or "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not HOSTNAME.match(value) or value.replace(".", "").isdigit():
        raise Invalid("호스트는 도메인 이름 또는 IP 주소여야 합니다.")
    return value.lower()


def check_port(value) -> int:
    try:
        port = int(str(value).strip())
    except ValueError:
        raise Invalid("포트는 숫자여야 합니다.") from None
    if not 1 <= port <= 65535:
        raise Invalid("포트는 1~65535 사이여야 합니다.")
    return port


def check_user(value: str) -> str:
    value = (value or "").strip()
    if not USER.match(value):
        raise Invalid("사용자 이름은 영문 소문자·숫자·_·-·. 조합으로 32자 이하입니다.")
    return value


def check_name(value: str) -> str:
    value = (value or "").strip()
    if not NAME.match(value):
        raise Invalid("이름은 1~40자이며 제어 문자를 쓸 수 없습니다.")
    return value


def check_key(value: str | None, home: Path) -> str | None:
    """Private key must be a regular file owned by this user inside home,
    not readable by group or others (OpenSSH refuses those anyway)."""
    if not value or not value.strip():
        return None
    path = Path(os.path.expanduser(value.strip()))
    if not path.is_absolute():
        raise Invalid("키 파일은 절대 경로 또는 ~/ 경로로 입력합니다.")
    try:
        real = path.resolve(strict=True)
    except OSError:
        raise Invalid("키 파일을 찾을 수 없습니다.") from None
    if home.resolve() not in real.parents:
        raise Invalid("키 파일은 홈 디렉터리 안에 있어야 합니다.")
    info = real.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise Invalid("키 파일은 현재 계정이 소유한 일반 파일이어야 합니다.")
    if info.st_mode & 0o077:
        raise Invalid("키 파일 권한이 너무 넓습니다. chmod 600 으로 바꾼 뒤 다시 등록하세요.")
    return str(real)


def options(target: Target, known_hosts: Path, timeout: int = TIMEOUT, batch: bool = True) -> list[str]:
    """Common OpenSSH options: no user config, no agent forwarding,
    strict host keys from TAC's own file only."""
    out = ["-F", "/dev/null",
           "-o", f"BatchMode={'yes' if batch else 'no'}",
           "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
           "-o", "StrictHostKeyChecking=yes",
           "-o", "GlobalKnownHostsFile=/dev/null",
           "-o", f"UserKnownHostsFile={known_hosts}",
           "-o", f"ConnectTimeout={timeout}",
           "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3"]
    if target.key:
        out += ["-o", "IdentitiesOnly=yes", "-i", target.key]
    if target.jump:
        out += ["-o", f"HostKeyAlias={target.known_name}", "-o", f"ProxyCommand={proxy_command(target, known_hosts)}"]
    return out


def proxy_command(target: Target, known_hosts: Path) -> str:
    """ssh -W through the jump host with the same strict options.

    OpenSSH's own -J does not pass -o options or -i to the jump hop, so the
    jump would be checked against ~/.ssh/known_hosts instead of TAC's file.
    The hop runs in batch mode: the jump host must accept the key login.
    """
    jump = target.jump
    if jump.jump:
        raise Invalid("경유 호스트는 한 단계만 지원합니다.")
    argv = ["ssh", *options(jump, known_hosts), "-p", str(jump.port), "-l", jump.user,
            "-W", f"{_bracket(target.host)}:{target.port}", "--", jump.host]
    # ssh runs ProxyCommand through /bin/sh and expands %-tokens first.
    return shlex.join(argv).replace("%", "%%")


MUX_SECONDS = 60


def mux_path(target: Target, known_hosts: Path) -> Path:
    """Socket of the shared connection for this route and key. The key is part
    of the name: a login with another key never rides on an open connection."""
    text = f"{target.route}|{target.key}|{target.jump.key if target.jump else ''}"
    return Path(known_hosts).parent / "mux" / hashlib.sha256(text.encode()).hexdigest()[:16]


def mux_options(target: Target, known_hosts: Path) -> list[str]:
    """Share one connection between short commands (lists, sizes, renames), so
    only the first pays for key exchange and login. Terminals, sftp and access
    checks keep connections of their own: a stalled transfer must not hold up
    typing, and a check has to prove a real login."""
    path = mux_path(target, known_hosts)
    if len(str(path)) > 80:     # a unix socket path holds 107 bytes, ssh adds a suffix
        return []
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        return []
    return ["-o", "ControlMaster=auto", "-o", f"ControlPath={str(path).replace('%', '%%')}",
            "-o", f"ControlPersist={MUX_SECONDS}"]


def unmux(target: Target, known_hosts: Path) -> None:
    """Close the shared connection: a changed key or route applies at once."""
    path = mux_path(target, known_hosts)
    if path.exists():
        run(["ssh", "-F", "/dev/null", "-O", "exit", "-o", f"ControlPath={str(path).replace('%', '%%')}", "--", target.host], timeout=5)


def ssh_argv(target: Target, known_hosts: Path, remote: list[str] | None = None, batch=True, tty=False,
             mux=False) -> list[str]:
    argv = ["ssh", *options(target, known_hosts, batch=batch), *(mux_options(target, known_hosts) if mux else []),
            "-p", str(target.port)]
    if tty:
        argv.append("-t")
    argv += ["-l", target.user, "--", target.host]
    if remote:
        # The remote side runs a shell: quote every word explicitly.
        argv.append(" ".join(shlex.quote(w) for w in remote))
    return argv


def sftp_argv(target: Target, known_hosts: Path, limit_kbit: int | None = None) -> list[str]:
    """limit_kbit: optional bandwidth cap (sftp -l, Kbit/s)."""
    limit = ["-l", str(int(limit_kbit))] if limit_kbit else []
    return ["sftp", *options(target, known_hosts), "-P", str(target.port), *limit, "-b", "-",
            f"{target.user}@{_bracket(target.host)}"]


def keyscan_argv(target: Target) -> list[str]:
    return ["ssh-keyscan", "-T", "5", "-p", str(target.port), "-t", "ed25519,ecdsa,rsa", "--", target.host]


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def display(argv: list[str]) -> str:
    """Copyable command line shown next to every action."""
    return shlex.join(argv)


# ---- outcome classification -------------------------------------------------

OUTCOMES = {
    "ok": ("성공", "접속과 인증에 성공했습니다."),
    "hostkey_unknown": ("호스트 키 미등록", "이 대상의 호스트 키가 PTAC에 등록되지 않았습니다. 지문을 확인하고 등록하세요."),
    "hostkey_changed": ("호스트 키 변경", "서버가 보낸 키가 등록된 키와 다릅니다. 서버 재설치일 수도 있지만 중간자 공격일 수 있으니 관리자에게 새 지문을 확인하기 전에는 접속하지 마세요."),
    "auth": ("인증 실패", "서버에는 도달했지만 사용자 이름 또는 키가 맞지 않습니다. 키 경로와 서버의 authorized_keys를 확인하세요."),
    "refused": ("연결 거부", "호스트에는 도달했지만 해당 포트에서 SSH가 수신하지 않습니다. 포트 번호와 sshd 상태를 확인하세요."),
    "timeout": ("시간 초과", "제한 시간 안에 응답이 없습니다. 방화벽, 경로, 서버 전원을 확인하세요."),
    "dns": ("이름 확인 실패", "호스트 이름을 주소로 바꿀 수 없습니다. 철자와 DNS 설정을 확인하세요."),
    "unreachable": ("경로 없음", "네트워크 경로가 없습니다. 주소와 라우팅을 확인하세요."),
    "closed": ("연결 끊김", "접속 중 서버가 연결을 끊었습니다. 서버 로그와 MaxStartups·세션 제한을 확인하세요."),
    "error": ("기타 오류", "분류하지 못한 오류입니다. 아래 원문을 확인하세요."),
    "remote_exit": ("원격 셸 종료", "접속은 정상이었고, 마지막 명령이 0이 아닌 종료 코드로 끝났습니다."),
}


def classify(code: int | None, stderr: str) -> str:
    text = stderr or ""
    if code == 0:
        return "ok"
    if code is None:
        return "timeout"
    if "REMOTE HOST IDENTIFICATION HAS CHANGED" in text or "Host key for" in text and "has changed" in text:
        return "hostkey_changed"
    if "Host key verification failed" in text or "No ED25519 host key is known" in text or re.search(r"No \w+ host key is known", text):
        return "hostkey_unknown"
    if "Permission denied" in text or "Too many authentication failures" in text:
        return "auth"
    if "Connection refused" in text:
        return "refused"
    if "timed out" in text or re.search(r"Timeout, server \S+ not responding", text):
        # ServerAlive gave up: the link went silent mid-session.
        return "timeout"
    if "Could not resolve hostname" in text or "Name or service not known" in text:
        return "dns"
    if "No route to host" in text or "Network is unreachable" in text:
        return "unreachable"
    if "Connection closed" in text or "Connection reset" in text or "kex_exchange_identification" in text:
        return "closed"
    return "error"


@dataclass
class Result:
    argv: list[str]
    code: int | None
    stdout: str
    stderr: str
    seconds: float
    cut: bool = False    # stdout was longer than the limit

    @property
    def outcome(self) -> str:
        return classify(self.code, self.stderr)


def run(argv: list[str], timeout: float, stdin: str | None = None, limit: int = OUTPUT_LIMIT) -> Result:
    start = time.monotonic()
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout,
                              encoding="utf-8", errors="replace",   # names on the server may use another encoding
                              env=clean_env(), check=False)
        code, out, err = done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired as e:
        code, out, err = None, _text(e.stdout), _text(e.stderr) + "\n(PTAC 제한 시간 초과)"
    return Result(argv, code, out[:limit], err[:OUTPUT_LIMIT], round(time.monotonic() - start, 3), len(out) > limit)


def _text(v) -> str:
    return v.decode(errors="replace") if isinstance(v, bytes) else (v or "")


def clean_env() -> dict:
    """No agent socket and a fixed locale so messages are classifiable."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "USER", "LOGNAME", "TERM")}
    keep.update(LC_ALL="C", LANG="C")
    return keep


# ---- host keys -------------------------------------------------------------

def scan(target: Target, known_hosts: Path | None = None) -> tuple[list[str], Result]:
    """Return known_hosts lines offered by the server (not yet trusted)."""
    if target.jump:
        return scan_via_jump(target, known_hosts)
    res = run(keyscan_argv(target), timeout=12)
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip() and not l.startswith("#")]
    return lines, res


def scan_via_jump(target: Target, known_hosts: Path) -> tuple[list[str], Result]:
    """ssh-keyscan cannot use a jump host. Instead connect once through the
    (already trusted) jump with authentication 'none' and let ssh write the
    offered key into a scratch file; nothing reaches TAC's file until the
    user confirms the fingerprint. The first -o value wins in ssh, so the
    overrides come before the common options."""
    with tempfile.TemporaryDirectory(prefix="tac-scan-") as d:
        scratch = Path(d) / "known_hosts"
        argv = ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={scratch}",
                "-o", "HashKnownHosts=no", "-o", "PreferredAuthentications=none", "-o", "UpdateHostKeys=no",
                *options(target, known_hosts, timeout=TIMEOUT), "-p", str(target.port),
                "-l", target.user, "--", target.host, "true"]
        res = run(argv, timeout=TIMEOUT * 2 + 10)
        text = scratch.read_text() if scratch.exists() else ""
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.startswith("#")]
    return lines, res


def fingerprints(lines: list[str]) -> list[tuple[str, str]]:
    """(key type, SHA256 fingerprint) for each scanned line."""
    out = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        res = run(["ssh-keygen", "-l", "-E", "sha256", "-f", "-"], timeout=5, stdin=line + "\n")
        bits = res.stdout.split()
        if res.code == 0 and len(bits) >= 2:
            out.append((parts[1], bits[1]))
    return out


def trust(known_hosts: Path, target: Target, lines: list[str]) -> None:
    """Replace this target's entries with the confirmed lines."""
    unmux(target, known_hosts)
    name = target.known_name
    valid = [l for l in lines if l.split()[0] == name]
    if not valid:
        raise Invalid("확인한 키가 이 대상과 일치하지 않습니다. 다시 조회하세요.")
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    old = known_hosts.read_text().splitlines() if known_hosts.exists() else []
    keep = [l for l in old if l.split() and l.split()[0] != name]
    tmp = known_hosts.with_suffix(".tmp")
    tmp.write_text("\n".join(keep + valid) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, known_hosts)


def forget(known_hosts: Path, target: Target) -> None:
    unmux(target, known_hosts)
    if not known_hosts.exists():
        return
    name = target.known_name
    keep = [l for l in known_hosts.read_text().splitlines() if l.split() and l.split()[0] != name]
    known_hosts.write_text("\n".join(keep) + ("\n" if keep else ""))


def known(known_hosts: Path, target: Target) -> list[tuple[str, str]]:
    if not known_hosts.exists():
        return []
    lines = [l for l in known_hosts.read_text().splitlines() if l.split() and l.split()[0] == target.known_name]
    return fingerprints(lines)


def check(target: Target, known_hosts: Path) -> Result:
    """Connect, authenticate, run `true`: the smallest proof of access."""
    return run(ssh_argv(target, known_hosts, ["true"]), timeout=TIMEOUT + 6)
