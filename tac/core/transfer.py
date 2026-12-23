"""SFTP transfers with interruption, resume and SHA-256 verification.

Each transfer runs `sftp -b -` in a worker thread. Interrupting it (user
cancel or a dropped link detected by ServerAlive) leaves a partial file;
resuming sends `put -a` / `get -a`, which continue from the partial size.
After every completed run both sides are hashed and compared.

Folders are planned by TAC, not by `put -R`: OpenSSH's recursive resume
fails on files that do not exist yet on the far side, and `-R` nests the
folder one level deeper when the destination already exists. Each run lists
what the receiving side already has and sends every file with plain put/get,
`-a` for a shorter partial file, or skips one that already has the full
size. Verification compares a per-file SHA-256 list from both sides.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import ssh
from .ssh import Invalid, Target

# Characters sftp batch quoting cannot carry, plus names that are not valid UTF-8.
UNSAFE = re.compile('[\x00-\x1f\x7f"\\\\*?\\[\\]\ufffd\ud800-\udfff]')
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


def check_local(path: str, home: Path, data: Path, folder: bool = False) -> Path:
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
    if not (real.is_file() or (folder and real.is_dir())):
        raise Invalid("일반 파일이나 폴더만 보낼 수 있습니다." if folder else "일반 파일만 보낼 수 있습니다.")
    if UNSAFE.search(str(real)):
        raise Invalid('파일 경로에 따옴표, 역슬래시, * ? [ ] 가 있으면 보낼 수 없습니다. 이름을 바꿔 주세요.')
    return real


FOLDER_LIMIT = 5000   # files per folder transfer

# Remote side of a folder: entries as type, size, relative path; exit 3 when
# the folder does not exist. Arguments arrive as $1, never in the script.
TREE_SCRIPT = ('cd -- "$1" 2>/dev/null || exit 3; '
               'find . -mindepth 1 \\( -type d -printf "d\\t0\\t%P\\0" \\) '
               '-o \\( -type f -printf "f\\t%s\\t%P\\0" \\) -o -printf "o\\t0\\t%P\\0"')
SUMS_SCRIPT = 'cd -- "$1" 2>/dev/null || exit 3; find . -type f -print0 | xargs -0 -r sha256sum'


class Tree:
    """Folder contents: directories and file sizes by relative path."""

    def __init__(self, dirs=(), files=None, skipped=()):
        self.dirs = sorted(dirs)
        self.files = dict(files or {})
        self.skipped = list(skipped)

    @property
    def size(self) -> int:
        return sum(self.files.values())


def local_tree(root: Path) -> Tree:
    """Walk a local folder without following links; links and special files
    are skipped (sftp would refuse them anyway) and reported."""
    dirs, files, skipped = [], {}, []
    for base, subdirs, names in os.walk(root, followlinks=False):
        rel_base = Path(base).relative_to(root)
        for d in list(subdirs):
            p = Path(base) / d
            if p.is_symlink():
                skipped.append(str(rel_base / d))
                subdirs.remove(d)
            else:
                dirs.append((rel_base / d).as_posix())
        for n in names:
            p = Path(base) / n
            rel = (rel_base / n).as_posix()
            if p.is_symlink() or not p.is_file():
                skipped.append(rel)
            else:
                files[rel] = p.stat().st_size
        if len(files) > FOLDER_LIMIT:
            raise Invalid(f"폴더 안 파일이 {FOLDER_LIMIT}개를 넘습니다. 나눠서 보내세요.")
    bad = [r for r in [*dirs, *files] if UNSAFE.search(r)]
    if bad:
        raise Invalid("전송할 수 없는 이름이 있습니다(따옴표·역슬래시·* ? [ ]): " + ", ".join(bad[:3]) + (" …" if len(bad) > 3 else ""))
    return Tree(dirs, files, skipped)


def remote_tree(target: Target, known: Path, path: str) -> Tree | None:
    """None if the folder does not exist; Invalid if the server is not reachable."""
    res = ssh.run(ssh.ssh_argv(target, known, ["sh", "-c", TREE_SCRIPT, "tac", path]), timeout=60, limit=ssh.LISTING_LIMIT)
    if res.code is None or res.code == 255:
        title, text = ssh.OUTCOMES[res.outcome]
        raise Invalid(f"{title} · {text}")
    if res.code == 3:
        return None
    if res.cut:
        raise Invalid("원격 폴더의 목록이 너무 큽니다. 하위 폴더별로 나눠 주세요.")
    dirs, files, skipped = [], {}, []
    for item in res.stdout.split("\0"):
        kind, _, rest = item.partition("\t")
        size, _, rel = rest.partition("\t")
        if not rel:
            continue
        if kind == "d":
            dirs.append(rel)
        elif kind == "f" and size.isascii() and size.isdigit():
            files[rel] = int(size)
        else:
            skipped.append(rel)
    return Tree(dirs, files, skipped)


def check_download(tree: Tree) -> Tree:
    """The list comes from the server, which may be hostile or taken over: a
    name must stay inside the download folder and inside its quotes. The folder
    is listed again on every run, so every list is checked, not only the first."""
    names = [*tree.dirs, *tree.files]
    if len(tree.files) > FOLDER_LIMIT:
        raise Invalid(f"폴더 안 파일이 {FOLDER_LIMIT}개를 넘습니다. 하위 폴더별로 받으세요.")
    bad = [r for r in names if UNSAFE.search(r) or any(p in ("", ".", "..") for p in r.split("/"))]
    if bad:
        raise Invalid("받을 수 없는 이름이 있습니다(따옴표·역슬래시·* ? [ ]·상위 폴더): " + ", ".join(ascii(r)[1:81] for r in bad[:3]))
    return tree


def quoted(path: str) -> str:
    """One argument of an sftp batch line. A quote or a line break would start
    a new command, and `!` runs programs on this PC."""
    if UNSAFE.search(path):
        raise Invalid("전송할 수 없는 문자가 경로에 있습니다.")
    return f'"{path}"'


def local_sums(root: Path, rels) -> dict[str, str]:
    return {rel: sha256(root / rel) for rel in rels}


def remote_sums(target: Target, known: Path, path: str) -> tuple[dict[str, str] | None, ssh.Result]:
    res = ssh.run(ssh.ssh_argv(target, known, ["sh", "-c", SUMS_SCRIPT, "tac", path]), timeout=1800,
                  limit=ssh.LISTING_LIMIT)
    if res.code != 0 or res.cut:
        return None, res
    out = {}
    for line in res.stdout.splitlines():
        digest, _, rel = line.partition("  ")
        if re.fullmatch(r"[0-9a-f]{64}", digest) and rel.startswith("./"):
            out[rel[2:]] = digest
    return out, res


def manifest_digest(sums: dict[str, str]) -> str:
    """One SHA-256 for a whole folder: over the sorted 'hash  path' lines."""
    text = "".join(f"{sums[k]}  {k}\n" for k in sorted(sums))
    return hashlib.sha256(text.encode()).hexdigest()


def plan_folder(direction: str, local: str, remote: str, src: Tree, have: dict[str, int], fresh: bool) -> tuple[str, dict]:
    """sftp batch for one folder run. have = sizes already on the receiving
    side. Returns (script, counts)."""
    lines, counts = [], {"new": 0, "resume": 0, "skip": 0}
    if direction == "upload":
        # '-' lets the batch go on when the folder is already there.
        lines.append(f"-mkdir {quoted(remote)}")
        lines += [f"-mkdir {quoted(f'{remote}/{d}')}" for d in src.dirs]
    for rel, size in sorted(src.files.items()):
        got = have.get(rel)
        if not fresh and got == size:
            counts["skip"] += 1
            continue
        part = "-a " if not fresh and got is not None and got < size else ""
        counts["resume" if part else "new"] += 1
        if direction == "upload":
            lines.append(f"put {part}{quoted(f'{local}/{rel}')} {quoted(f'{remote}/{rel}')}")
        else:
            lines.append(f"get {part}{quoted(f'{remote}/{rel}')} {quoted(f'{local}/{rel}')}")
    return "".join(l + "\n" for l in lines), counts


def batch(direction: str, local: str, remote: str, resume: bool) -> str:
    flag = "-a " if resume else ""
    if direction == "upload":
        return f"put {flag}{quoted(local)} {quoted(remote)}\n"
    return f"get {flag}{quoted(remote)} {quoted(local)}\n"


def remote_stat(target: Target, known: Path, path: str, strict: bool = False) -> tuple[str, int] | None:
    """('file'|'dir'|'other', size) of a remote path, None if it does not
    exist. With strict=True a connection failure (ssh exit 255) is an error
    instead of 'no file'."""
    res = ssh.run(ssh.ssh_argv(target, known, ["stat", "-c", "%F|%s", "--", path]), timeout=15)
    if strict and (res.code is None or res.code == 255):
        title, text = ssh.OUTCOMES[res.outcome]
        raise Invalid(f"{title} · {text}")
    kind, _, size = res.stdout.strip().partition("|")
    if res.code != 0 or not size.isdigit():
        return None
    return {"regular file": "file", "regular empty file": "file", "directory": "dir"}.get(kind, "other"), int(size)


def remote_size(target: Target, known: Path, path: str, strict: bool = False) -> int | None:
    """Size of a remote file, None if it does not exist."""
    info = remote_stat(target, known, path, strict)
    return info[1] if info else None


def remote_sha(target: Target, known: Path, path: str) -> tuple[str | None, ssh.Result]:
    res = ssh.run(ssh.ssh_argv(target, known, ["sha256sum", "--", path]), timeout=600)
    digest = res.stdout.split()[0] if res.code == 0 and res.stdout.split() else None
    return (digest if digest and re.fullmatch(r"[0-9a-f]{64}", digest) else None), res


def tied(argv: list[str]) -> list[str]:
    """Run argv so that it ends when TAC ends, even if TAC is killed. Without
    this sftp keeps sending while the restarted TAC says the transfer stopped,
    and resuming puts a second writer on the same file. The parent-death signal
    follows the thread that started the process; that thread waits for it."""
    setpriv = shutil.which("setpriv")
    return [setpriv, "--pdeathsig", "TERM", "--", *argv] if setpriv else argv


MAX_ACTIVE = 2   # sftp processes at once; the rest wait in the queue


class Planning:
    """Placeholder in Manager.procs while a folder run is being planned."""

    def terminate(self):
        pass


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
        return self.store.target(host)

    # -- create ---------------------------------------------------------------
    def create(self, host, direction: str, local: str, remote: str, overwrite: bool = False) -> int:
        """A file or a whole folder: the kind follows what the source is."""
        remote = check_remote(remote)
        t = self.target(host)
        if direction == "upload":
            src = check_local(local, self.home, self.data, folder=True)
            if src.is_dir():
                return self.create_folder_upload(host, src, remote, overwrite)
            exists = remote_size(t, self.known, remote, strict=True)
            if exists is not None and not overwrite:
                raise Invalid("원격에 같은 이름의 파일이 있습니다. 덮어쓰기를 선택하거나 이름을 바꾸세요.")
            size, local_path = src.stat().st_size, str(src)
        elif direction == "download":
            info = remote_stat(t, self.known, remote, strict=True)
            if info is None:
                raise Invalid("원격 파일을 찾을 수 없습니다. 경로를 확인하세요.")
            if info[0] == "dir":
                return self.create_folder_download(host, remote, overwrite)
            if info[0] != "file":
                raise Invalid("일반 파일과 폴더만 받을 수 있습니다.")
            size = info[1]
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

    def create_folder_upload(self, host, src: Path, remote: str, overwrite: bool = False) -> int:
        tree = local_tree(src)
        if not tree.files:
            raise Invalid("보낼 파일이 없는 폴더입니다.")
        info = remote_stat(self.target(host), self.known, remote, strict=True)
        if info is not None:
            if info[0] != "dir":
                raise Invalid("원격에 같은 이름의 파일이 있습니다. 다른 이름을 쓰세요.")
            if not overwrite:
                raise Invalid(f"원격에 같은 이름의 폴더가 있습니다: {Path(remote).name}. 덮어쓰기를 선택하면 안에 합칩니다.")
        return self.store.add_transfer(host_id=host["id"], direction="upload", local=str(src), remote=remote,
                                       size=tree.size, kind="folder")

    def create_folder_download(self, host, remote: str, overwrite: bool = False) -> int:
        tree = remote_tree(self.target(host), self.known, remote)
        if tree is None:
            raise Invalid("원격 폴더를 찾을 수 없습니다.")
        check_download(tree)
        if not tree.files:
            raise Invalid("받을 파일이 없는 폴더입니다.")
        dest = self.downloads() / f"{host['id']}-{Path(remote).name}"
        if dest.exists() and not overwrite:
            raise Invalid("받은 파일 폴더에 같은 이름이 있습니다. 덮어쓰기를 선택하세요.")
        if dest.is_dir() and not dest.is_symlink():
            shutil.rmtree(dest)
        elif dest.exists():
            dest.unlink()
        return self.store.add_transfer(host_id=host["id"], direction="download", local=str(dest), remote=remote,
                                       size=tree.size, kind="folder")

    def create_staged_folder(self, host, staged: Path, remote: str, overwrite: bool = False) -> int:
        """Browser folder upload kept under data/uploads like single files."""
        real = staged.resolve(strict=True)
        if self.uploads().resolve() not in real.parents or not real.is_dir():
            raise Invalid("업로드 임시 폴더가 올바르지 않습니다.")
        return self.create_folder_upload(host, real, check_remote(remote), overwrite)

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
            again = ("interrupted", "failed", "mismatch") if row["kind"] == "folder" else ("interrupted", "failed")
            if resume and not queued and row["state"] not in again:
                raise Invalid("중단되었거나 실패한 전송만 이어 보낼 수 있습니다.")
            if row["state"] == "mismatch":
                resume = False   # a folder whose hashes differ is sent again in full
            if len(self.procs) >= self.max_active:
                self.store.update_transfer(tid, state="queued", resume=1 if resume else 0,
                                           message="앞선 전송이 끝나면 자동으로 시작합니다.")
                return
            host = self.store.host(row["host_id"])
            t = self.target(host)
            argv = ssh.sftp_argv(t, self.known, self.limit)
            # The slot is taken now; a folder is planned in the worker thread
            # because listing the far side takes an ssh round trip.
            self.procs[tid] = Planning()
            self.cancelled.discard(tid)
        self.samples[tid] = []
        self.store.update_transfer(tid, state="running", attempts=row["attempts"] + 1, message="")
        threading.Thread(target=self._wait, args=(tid, row, t, argv, resume, host), daemon=True).start()

    def _plan(self, row, t: Target, resume: bool) -> str:
        if row["kind"] != "folder":
            return batch(row["direction"], row["local"], row["remote"], resume)
        # A first run, or a retry after a hash mismatch, sends every file.
        fresh = not resume
        local = Path(row["local"])
        if row["direction"] == "upload":
            src = local_tree(local)
            dest = remote_tree(t, self.known, row["remote"]) if not fresh else None
            have = dest.files if dest else {}
        else:
            src = remote_tree(t, self.known, row["remote"])
            if src is None:
                raise Invalid("원격 폴더가 사라졌습니다.")
            check_download(src)
            for d in ["", *src.dirs]:
                (local / d).mkdir(parents=True, exist_ok=True)
            have = {} if fresh else local_tree(local).files
        script, counts = plan_folder(row["direction"], str(local), row["remote"], src, have, fresh)
        note = f"파일 {len(src.files)}개 · 새로 {counts['new']} · 이어서 {counts['resume']} · 그대로 {counts['skip']}"
        if src.skipped:
            note += f" · 링크·특수 파일 {len(src.skipped)}개 제외"
        self.store.update_transfer(row["id"], size=src.size, message=note)
        host = self.store.host(row["host_id"])
        self.store.log("폴더 전송 계획", host["name"], row["remote"], "ok", detail=note)
        return script

    def _wait(self, tid, row, t, argv, resume, host):
        start = time.monotonic()
        script, err, proc = "", "", None
        try:
            try:
                script = self._plan(row, t, resume)
            except (OSError, ValueError) as e:   # Invalid is a ValueError
                err = str(e)
            if not err and tid not in self.cancelled:
                proc = subprocess.Popen(tied(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        encoding="utf-8", errors="replace", env=ssh.clean_env())
                with self.lock:
                    self.procs[tid] = proc
                if tid in self.cancelled:
                    proc.terminate()
                _, err = proc.communicate(script)
        finally:
            with self.lock:
                self.procs.pop(tid, None)
                self.samples.pop(tid, None)
        try:
            if proc is None:
                cancelled = tid in self.cancelled
                self.store.update_transfer(tid, state="interrupted" if cancelled else "failed",
                                           message="사용자가 중단했습니다." if cancelled else f"전송 준비 실패 · {err}")
                self.store.log("전송 준비", host["name"], ssh.display(argv), "cancelled" if cancelled else "failed",
                               round(time.monotonic() - start, 2), err)
            else:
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

    def verify_folder(self, row, host) -> str:
        tid, t = row["id"], self.target(host)
        local = Path(row["local"])
        try:
            mine = local_tree(local) if row["direction"] == "download" or local.is_dir() else None
        except (Invalid, OSError) as e:
            self.store.update_transfer(tid, state="failed", message=f"로컬 폴더를 읽을 수 없습니다: {e}")
            return "failed"
        theirs, res = remote_sums(t, self.known, row["remote"])
        if mine is None or theirs is None:
            self.store.update_transfer(tid, state="mismatch", message="양쪽 SHA-256 목록을 만들지 못했습니다. 다시 검증하세요.")
            return "mismatch"
        ours = local_sums(local, mine.files)
        if row["direction"] == "upload":
            # Only what was sent counts: the remote folder may hold more.
            theirs = {k: v for k, v in theirs.items() if k in ours}
        missing = sorted(set(ours) ^ set(theirs))
        differ = sorted(k for k in set(ours) & set(theirs) if ours[k] != theirs[k])
        state = "verified" if not missing and not differ else "mismatch"
        if state == "verified":
            msg = f"파일 {len(ours)}개의 SHA-256이 모두 같습니다."
        else:
            names = (differ + missing)[:3]
            msg = f"다른 파일 {len(differ)}개 · 한쪽에만 있는 파일 {len(missing)}개 ({', '.join(names)}{' …' if len(differ) + len(missing) > 3 else ''}). 다시 보내기로 전부 다시 전송합니다."
        self.store.update_transfer(tid, state=state, local_sha=manifest_digest(ours), remote_sha=manifest_digest(theirs),
                                   message=msg)
        self.store.log("폴더 해시 검증", host["name"], ssh.display(res.argv), state, res.seconds, msg)
        if state == "verified" and row["direction"] == "upload":
            self._drop_staged(local)
        return state

    def verify(self, tid: int) -> str:
        row = self.store.transfer(tid)
        host = self.store.host(row["host_id"])
        if row["kind"] == "folder":
            return self.verify_folder(row, host)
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
            if up in path.resolve().parents and path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
                if path.parent != up and not any(path.parent.iterdir()):
                    path.parent.rmdir()
            elif up in path.resolve().parents:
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
        if row["kind"] == "folder":
            return self._folder_progress(row)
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

    def _folder_progress(self, row) -> int | None:
        tid = row["id"]
        cached = self.cache.get(tid)
        if cached and time.monotonic() - cached[0] < 2.5:
            return cached[1]
        try:
            if row["direction"] == "download":
                done = local_tree(Path(row["local"])).size if Path(row["local"]).is_dir() else 0
            else:
                # Count only files that are part of this folder transfer.
                src = local_tree(Path(row["local"]))
                tree = remote_tree(self.target(self.store.host(row["host_id"])), self.known, row["remote"])
                done = sum(min(sz, src.files[k]) for k, sz in tree.files.items() if k in src.files) if tree else 0
        except (Invalid, OSError):
            done = None
        self.cache[tid] = (time.monotonic(), done)
        if done is not None:
            self.last_seen[tid] = done
            if tid in self.samples:
                series = self.samples[tid]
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
