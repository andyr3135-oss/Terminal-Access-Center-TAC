"""SFTP transfers with interruption, resume and SHA-256 verification.

Each transfer runs `sftp -b -` in a worker thread. Interrupting it (user
cancel or a dropped link detected by ServerAlive) leaves a partial file;
resuming sends `put -a` / `get -a`, which continue from the partial size.
After every completed run both sides are hashed and compared.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import ssh
from .ssh import Invalid, Target

UNSAFE = re.compile(r'[\x00-\x1f\x7f"\\*?\[\]]')
STATES = {
    "ready": "준비", "queued": "대기열", "running": "전송 중", "interrupted": "중단됨", "failed": "실패",
    "verifying": "검증 중", "verified": "검증 완료", "mismatch": "해시 불일치",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_remote(path: str) -> str:
    path = (path or "").strip()
    if not path or len(path) > 1024 or UNSAFE.search(path):
        raise Invalid('원격 경로에는 제어 문자, 따옴표, 역슬래시, * ? [ ] 를 쓸 수 없습니다.')
    if path.endswith("/"):
        raise Invalid("원격 경로는 파일 이름까지 입력합니다.")
    return path


def check_local(path: str, home: Path, data: Path) -> Path:
    raw = Path(os.path.expanduser((path or "").strip()))
    if not raw.is_absolute():
        raise Invalid("보낼 파일은 절대 경로 또는 ~/ 경로로 입력합니다.")
    try:
        real = raw.resolve(strict=True)
    except OSError:
        raise Invalid("보낼 파일을 찾을 수 없습니다.") from None
    if home.resolve() not in real.parents:
        raise Invalid("보낼 파일은 홈 디렉터리 안에 있어야 합니다.")
    if data.resolve() == real or data.resolve() in real.parents:
        raise Invalid("TAC 데이터 폴더의 파일은 보낼 수 없습니다.")
    if not real.is_file():
        raise Invalid("일반 파일만 보낼 수 있습니다.")
    if UNSAFE.search(str(real)):
        raise Invalid('파일 경로에 따옴표, 역슬래시, * ? [ ] 가 있으면 보낼 수 없습니다. 이름을 바꿔 주세요.')
    return real


def batch(direction: str, local: str, remote: str, resume: bool) -> str:
    flag = "-a " if resume else ""
    if direction == "upload":
        return f'put {flag}"{local}" "{remote}"\n'
    return f'get {flag}"{remote}" "{local}"\n'


def remote_size(target: Target, known: Path, path: str, strict: bool = False) -> int | None:
    """Size of a remote file, None if it does not exist. With strict=True a
    connection failure (ssh exit 255) is an error instead of 'no file'."""
    res = ssh.run(ssh.ssh_argv(target, known, ["stat", "-c", "%s", "--", path]), timeout=15)
    if strict and (res.code is None or res.code == 255):
        title, text = ssh.OUTCOMES[res.outcome]
        raise Invalid(f"{title} · {text}")
    try:
        return int(res.stdout.strip()) if res.code == 0 else None
    except ValueError:
        return None


def remote_sha(target: Target, known: Path, path: str) -> tuple[str | None, ssh.Result]:
    res = ssh.run(ssh.ssh_argv(target, known, ["sha256sum", "--", path]), timeout=600)
    digest = res.stdout.split()[0] if res.code == 0 and res.stdout.split() else None
    return (digest if digest and re.fullmatch(r"[0-9a-f]{64}", digest) else None), res


MAX_ACTIVE = 2   # sftp processes at once; the rest wait in the queue


class Manager:
    """Runs at most one sftp per transfer id; state lives in the store."""

    def __init__(self, store, known: Path, home: Path, data: Path, limit_kbit: int | None = None,
                 max_active: int = MAX_ACTIVE):
        self.store, self.known, self.home, self.data = store, known, home, data
        self.limit = limit_kbit
        self.max_active = max_active
        self.procs: dict[int, subprocess.Popen] = {}
        self.cancelled: set[int] = set()
        self.samples: dict[int, list[tuple[float, int]]] = {}
        self.cache: dict[int, tuple[float, int | None]] = {}
        self.last_seen: dict[int, int] = {}
        self.lock = threading.Lock()
        self.recover()

    def recover(self) -> None:
        """A transfer that was running when TAC stopped has no process any
        more: mark it interrupted so it can be resumed, never 'running'."""
        for row in self.store.transfers_in(("running", "verifying")):
            self.store.update_transfer(row["id"], state="interrupted",
                                       message="TAC가 종료되어 전송이 멈췄습니다. 이어 보내기로 계속할 수 있습니다.")
        self._next()

    def uploads(self) -> Path:
        d = self.data / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def downloads(self) -> Path:
        d = self.data / "downloads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def target(self, host) -> Target:
        return Target(host["host"], host["port"], host["user"], host["key"])

    # -- create ---------------------------------------------------------------
    def create(self, host, direction: str, local: str, remote: str, overwrite: bool = False) -> int:
        remote = check_remote(remote)
        t = self.target(host)
        if direction == "upload":
            src = check_local(local, self.home, self.data)
            exists = remote_size(t, self.known, remote, strict=True)
            if exists is not None and not overwrite:
                raise Invalid("원격에 같은 이름의 파일이 있습니다. 덮어쓰기를 선택하거나 이름을 바꾸세요.")
            size, local_path = src.stat().st_size, str(src)
        elif direction == "download":
            size = remote_size(t, self.known, remote, strict=True)
            if size is None:
                raise Invalid("원격 파일을 찾을 수 없거나 접속할 수 없습니다. 접속 점검을 먼저 실행하세요.")
            name = Path(remote).name
            dest = self.downloads() / f"{host['id']}-{name}"
            if dest.exists() and not overwrite:
                raise Invalid("받은 파일 폴더에 같은 이름이 있습니다. 덮어쓰기를 선택하세요.")
            if dest.exists():
                dest.unlink()
            local_path = str(dest)
        else:
            raise Invalid("전송 방향이 올바르지 않습니다.")
        return self.store.add_transfer(host_id=host["id"], direction=direction, local=local_path,
                                       remote=remote, size=size)

    def create_staged(self, host, staged: Path, remote: str, overwrite: bool = False) -> int:
        """Upload of a file the browser handed to TAC (kept under data/uploads
        until it is verified on the server, so resume still works)."""
        remote = check_remote(remote)
        real = staged.resolve(strict=True)
        if self.uploads().resolve() not in real.parents or UNSAFE.search(str(real)):
            raise Invalid("업로드 임시 파일이 올바르지 않습니다.")
        if remote_size(self.target(host), self.known, remote, strict=True) is not None and not overwrite:
            raise Invalid(f"원격에 같은 이름의 파일이 있습니다: {Path(remote).name}. 덮어쓰기를 선택하세요.")
        return self.store.add_transfer(host_id=host["id"], direction="upload", local=str(real),
                                       remote=remote, size=real.stat().st_size)

    # -- run ------------------------------------------------------------------
    def start(self, tid: int, resume: bool = False, queued: bool = False) -> None:
        with self.lock:
            if tid in self.procs:
                raise Invalid("이미 전송 중입니다.")
            row = self.store.transfer(tid)
            if not row:
                raise Invalid("전송을 찾을 수 없습니다.")
            if resume and not queued and row["state"] not in ("interrupted", "failed"):
                raise Invalid("중단되었거나 실패한 전송만 이어 보낼 수 있습니다.")
            if len(self.procs) >= self.max_active:
                self.store.update_transfer(tid, state="queued", resume=1 if resume else 0,
                                           message="앞선 전송이 끝나면 자동으로 시작합니다.")
                return
            host = self.store.host(row["host_id"])
            argv = ssh.sftp_argv(self.target(host), self.known, self.limit)
            script = batch(row["direction"], row["local"], row["remote"], resume)
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, env=ssh.clean_env())
            self.procs[tid] = proc
            self.cancelled.discard(tid)
        self.samples[tid] = []
        self.store.update_transfer(tid, state="running", attempts=row["attempts"] + 1, message="")
        threading.Thread(target=self._wait, args=(tid, proc, argv, script, resume, host), daemon=True).start()

    def _wait(self, tid, proc, argv, script, resume, host):
        start = time.monotonic()
        try:
            out, err = proc.communicate(script)
        finally:
            with self.lock:
                self.procs.pop(tid, None)
                self.samples.pop(tid, None)
        try:
            self._finish(tid, proc, argv, script, resume, host, start, err)
        finally:
            self._next()

    def _next(self) -> None:
        """Start the oldest queued transfer while a slot is free."""
        while True:
            with self.lock:
                if len(self.procs) >= self.max_active:
                    return
                queued = self.store.transfers_in(("queued",), oldest=True)
                if not queued:
                    return
                row = queued[0]
                self.store.update_transfer(row["id"], state="ready")
            try:
                self.start(row["id"], resume=bool(row.get("resume")), queued=True)
            except Invalid as e:
                self.store.update_transfer(row["id"], state="failed", message=str(e))

    def _finish(self, tid, proc, argv, script, resume, host, start, err):
        seconds = round(time.monotonic() - start, 2)
        row = self.store.transfer(tid)
        command = ssh.display(argv) + "  <<<  " + script.strip()
        action = ("이어 " if resume else "") + ("업로드" if row["direction"] == "upload" else "다운로드")
        if tid in self.cancelled or proc.returncode != 0:
            outcome = "cancelled" if tid in self.cancelled else ssh.classify(proc.returncode, err)
            done = self.progress(row)
            if done is None:
                # The link is down, so the server cannot be asked: keep the last
                # size we measured while it was still moving.
                done = self.last_seen.get(tid, row["done"])
            state = "interrupted" if outcome in ("cancelled", "timeout", "closed") or done else "failed"
            msg = "사용자가 중단했습니다." if outcome == "cancelled" else ssh.OUTCOMES.get(outcome, ssh.OUTCOMES["error"])[1]
            self.store.update_transfer(tid, state=state, done=done or 0, message=msg + ("\n" + err.strip()[-600:] if err.strip() and outcome != "cancelled" else ""))
            self.store.log(action, host["name"], command, state, seconds, err)
            return
        self.store.update_transfer(tid, state="verifying", done=row["size"] or 0)
        self.store.log(action, host["name"], command, "ok", seconds, err)
        self.verify(tid)

    def verify(self, tid: int) -> str:
        row = self.store.transfer(tid)
        host = self.store.host(row["host_id"])
        try:
            local = sha256(Path(row["local"]))
        except OSError as e:
            self.store.update_transfer(tid, state="failed", message=f"로컬 파일을 읽을 수 없습니다: {e.strerror}")
            return "failed"
        remote, res = remote_sha(self.target(host), self.known, row["remote"])
        state = "verified" if remote == local else "mismatch"
        msg = "" if state == "verified" else ("원격 해시를 계산하지 못했습니다." if remote is None else "양쪽 SHA-256이 다릅니다. 다시 전송하세요.")
        self.store.update_transfer(tid, state=state, local_sha=local, remote_sha=remote, message=msg)
        self.store.log("해시 검증", host["name"], ssh.display(res.argv) + " ; sha256sum " + row["local"], state, res.seconds, res.stderr)
        if state == "verified" and row["direction"] == "upload":
            self._drop_staged(Path(row["local"]))
        return state

    def _drop_staged(self, path: Path) -> None:
        """Browser uploads are copies: remove TAC's copy once the server
        copy is proven identical."""
        try:
            up = self.uploads().resolve()
            if up in path.resolve().parents:
                path.unlink()
                if path.parent != up and not any(path.parent.iterdir()):
                    path.parent.rmdir()
        except OSError:
            pass

    def cancel(self, tid: int) -> None:
        with self.lock:
            proc = self.procs.get(tid)
            if not proc:
                row = self.store.transfer(tid)
                if row and row["state"] == "queued":
                    self.store.update_transfer(tid, state="interrupted", message="대기열에서 뺐습니다. 이어 보내기로 다시 시작할 수 있습니다.")
                    return
                raise Invalid("진행 중인 전송이 아닙니다.")
            self.cancelled.add(tid)
            proc.terminate()

    def running(self, tid: int) -> bool:
        return tid in self.procs

    def progress(self, row) -> int | None:
        """Bytes present on the receiving side right now."""
        if row["direction"] == "download":
            try:
                done = Path(row["local"]).stat().st_size
            except OSError:
                done = 0
        else:
            # Uploads are measured on the server (one ssh round trip): reuse a
            # fresh reading so several open pages do not multiply the probes.
            cached = self.cache.get(row["id"])
            if cached and time.monotonic() - cached[0] < 2.5:
                return cached[1]
            host = self.store.host(row["host_id"])
            done = remote_size(self.target(host), self.known, row["remote"])
            self.cache[row["id"]] = (time.monotonic(), done)
        if done is not None:
            self.last_seen[row["id"]] = done
        if done is not None and row["id"] in self.samples:
            series = self.samples[row["id"]]
            series.append((time.monotonic(), done))
            del series[:-8]
        return done

    def rate(self, tid: int, size: int | None, done: int | None) -> tuple[float | None, float | None]:
        """(bytes per second over the last few samples, seconds left)."""
        series = self.samples.get(tid) or []
        if len(series) < 2:
            return None, None
        (t0, b0), (t1, b1) = series[0], series[-1]
        if t1 - t0 < 0.5 or b1 < b0:
            return None, None
        speed = (b1 - b0) / (t1 - t0)
        left = (size - done) / speed if speed > 0 and size and done is not None else None
        return speed, left
