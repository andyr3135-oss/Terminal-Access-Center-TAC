"""Interactive ssh sessions in a pseudo-terminal, relayed to the browser.

The browser never gets a shell on this PC: each session execs exactly one
argv (ssh to a registered target, or ssh-copy-id) in a new pty. Output is
kept in a bounded ring so a reconnecting page can resume from its last
offset; keystrokes are written to the pty as-is. Session contents are never
stored or logged; the audit trail gets only start, end, duration and the
classified outcome.
"""
from __future__ import annotations

import fcntl
import os
import pty
import secrets
import signal
import struct
import termios
import threading
import time

from . import ssh

RING = 1 << 20        # bytes of scrollback kept for re-attach
TAIL = 4096           # bytes kept to classify how ssh ended
MAX_SESSIONS = 6
IDLE_SECONDS = 30 * 60


class Session:
    def __init__(self, argv: list[str], owner: str, label: str, cols: int = 100, rows: int = 30,
                 on_exit=None, env: dict | None = None):
        self.id = secrets.token_urlsafe(12)
        self.argv, self.owner, self.label = argv, owner, label
        self.started = time.time()
        self.seen = time.monotonic()
        self.buf = bytearray()
        self.base = 0                 # stream offset of buf[0]
        self.tail = bytearray()
        self.closed = False
        self.code: int | None = None
        self.on_exit = on_exit
        self.cond = threading.Condition()
        env = {**ssh.clean_env(), **(env or {}), "TERM": "xterm-256color"}
        pid, fd = pty.fork()
        if pid == 0:  # child: replace with the one allowed program
            try:
                os.execvpe(argv[0], argv, env)
            finally:
                os._exit(127)
        self.pid, self.fd = pid, fd
        self.resize(cols, rows)
        threading.Thread(target=self._pump, daemon=True).start()

    # -- io -------------------------------------------------------------------
    def _pump(self):
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                break
            with self.cond:
                self.buf += chunk
                if len(self.buf) > RING:
                    drop = len(self.buf) - RING
                    del self.buf[:drop]
                    self.base += drop
                self.tail = (self.tail + chunk)[-TAIL:]
                self.cond.notify_all()
        try:
            _, status = os.waitpid(self.pid, 0)
            self.code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            self.code = None
        try:
            os.close(self.fd)
        except OSError:
            pass
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        if self.on_exit:
            self.on_exit(self)

    def read(self, pos: int, wait: float = 15.0) -> tuple[bytes, int]:
        """Bytes after stream offset `pos`, waiting up to `wait` seconds."""
        self.seen = time.monotonic()
        deadline = time.monotonic() + wait
        with self.cond:
            while pos >= self.base + len(self.buf) and not self.closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            pos = max(pos, self.base)
            data = bytes(self.buf[pos - self.base:])
            return data, self.base + len(self.buf)

    def write(self, data: bytes) -> None:
        self.seen = time.monotonic()
        if self.closed:
            return
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
            except OSError:
                return
            view = view[n:]

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 200))
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def close(self) -> None:
        if self.closed:
            return
        for sig, pause in ((signal.SIGHUP, 1.5), (signal.SIGKILL, 0)):
            try:
                os.kill(self.pid, sig)
            except ProcessLookupError:
                return
            end = time.monotonic() + pause
            while not self.closed and time.monotonic() < end:
                time.sleep(0.05)
            if self.closed:
                return

    # -- result ---------------------------------------------------------------
    @property
    def outcome(self) -> str | None:
        """None while running. ssh exits 255 on connection or auth errors;
        any other code is the remote shell's own exit status."""
        if not self.closed:
            return None
        if self.code == 255 or self.code is None:
            return ssh.classify(255, self.tail.decode(errors="replace"))
        return "ok" if self.code == 0 else "remote_exit"

    @property
    def seconds(self) -> float:
        return round(time.time() - self.started, 1)


class Terminals:
    def __init__(self):
        self.items: dict[str, Session] = {}
        self.lock = threading.Lock()

    def open(self, argv, owner, label, cols=100, rows=30, on_exit=None, env=None) -> Session:
        with self.lock:
            self._reap()
            live = [s for s in self.items.values() if not s.closed]
            if len(live) >= MAX_SESSIONS:
                raise ssh.Invalid(f"동시에 열 수 있는 터미널은 {MAX_SESSIONS}개입니다. 쓰지 않는 터미널을 닫으세요.")
            s = Session(argv, owner, label, cols, rows, on_exit, env)
            self.items[s.id] = s
            return s

    def get(self, sid: str, owner: str) -> Session | None:
        s = self.items.get(sid)
        return s if s and secrets.compare_digest(s.owner, owner) else None

    def live(self, owner: str) -> list[Session]:
        return [s for s in self.items.values() if s.owner == owner and not s.closed]

    def _reap(self):
        now = time.monotonic()
        for sid, s in list(self.items.items()):
            if not s.closed and now - s.seen > IDLE_SECONDS:
                s.close()
            if s.closed and now - s.seen > 600:
                self.items.pop(sid, None)

    def close_all(self):
        for s in list(self.items.values()):
            s.close()
