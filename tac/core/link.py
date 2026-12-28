"""Work on servers that belongs to a PIOC ticket.

PIOC is the ticket desk on the same PC. A technician presses a button on a
ticket and the browser arrives here with a one-time code. PTAC redeems it over
a signed local request, opens the server the user picked for that ticket, and
reports back: when the connection opened and how it ended, plus the note the
technician writes. Nothing typed or shown in a terminal is sent.

Off until a key from PIOC is pasted in. Records wait in the database while
PIOC is away. The message format is described in PIOC's itoc/core/access.py.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shlex
import sys
import threading
import time
from pathlib import Path

from .ssh import OUTCOMES, Invalid
from .store import Store, now

HELLO = 60            # seconds between signs of life
RETRY = 15            # seconds between tries while something waits
TIMEOUT = 5
KEEP_DAYS = 30
SCHEMA = """
create table if not exists works(
  id text primary key, ticket integer not null, title text not null, rank text not null, server text not null, service text not null,
  person text not null, hid integer, state text not null default '', created text not null);
create table if not exists accesses(id text primary key, work text not null, name text not null, started text not null, ended text);
create table if not exists link_out(seq integer primary key, body text not null, state text not null default 'waiting', at text not null);
"""


class Unreachable(Invalid):
    """PIOC gave no answer we can trust: try again later."""


def sign(key: str, stamp: str, body: bytes, way: str) -> str:
    return hmac.new(key.encode(), f"{way}\n{stamp}\n".encode() + body, hashlib.sha256).hexdigest()


def plain(v, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", v)[:limit].strip() if isinstance(v, str) else ""


def target_name(target: str) -> str:
    """What PLAC watches: a service, "memory" or "disk:<mount point>"."""
    return "서버 접속" if target == "server" else "메모리" if target == "memory" else f"디스크 {target[5:]}" if target.startswith("disk:/") else target


def look_command(target: str) -> str | None:
    """Read-only first look, put into the terminal for the user to run."""
    if target == "server":      # it could not be reached; by now it can
        return "uptime; last -x | head -n 8"
    if target == "memory":
        return "free -h; ps -eo pid,user,rss,comm --sort=-rss | head -n 12"
    if target.startswith("disk:/"):
        at = shlex.quote(target[5:])
        return f"df -h -- {at}; df -i -- {at}; du -axhd1 -- {at} 2>/dev/null | sort -h | tail -n 15"
    return f"systemctl status --no-pager -l -- {shlex.quote(target)}" if target else None


class Link:
    def __init__(self, store: Store, data: Path):
        self.store, self.path, self.lockfile = store, Path(data) / "link.json", Path(data) / "link.lock"
        with store.lock, store.db() as db:
            db.executescript(SCHEMA)
        self.port = None              # our own port, once this PTAC speaks for the data folder
        self.held = None
        self.sending = threading.Lock()
        self.bell = threading.Event()
        self.error, self.ok_at = "", None

    # -- one PTAC per data folder --------------------------------------------
    def start(self, port: int) -> bool:
        """Begin talking to PIOC. False when another PTAC already does."""
        held = open(self.lockfile, "a")
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            held.close()
            return False
        self.held, self.port = held, port
        for a in self.store.q("select * from accesses where ended is null"):     # PTAC died with these open
            self._end(a, None, "PTAC가 꺼져 확인하지 못함")
        threading.Thread(target=self._loop, name="pioc-link", daemon=True).start()
        return True

    def _loop(self):
        while True:
            try:
                self.flush(hello=True)
            except Exception as e:      # the next round tries again
                print(f"PTAC: PIOC 연결 처리 오류 {type(e).__name__}", file=sys.stderr)
            waiting = self.store.q("select 1 from link_out where state='waiting' limit 1")
            self.bell.wait(RETRY if waiting or self.error else HELLO)
            self.bell.clear()

    # -- settings ---------------------------------------------------------------
    def conf(self) -> dict | None:
        try:
            c = json.loads(self.path.read_text())
            return {"port": int(c["port"]), "key": str(c["key"])}
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            self.error = "연결 설정 파일을 읽지 못했습니다. 다시 연결하세요."
            return None

    def connect(self, port: str, key: str) -> None:
        if self.port is None:
            raise Invalid("다른 PTAC가 이미 실행 중입니다. 먼저 켠 PTAC에서 연결하세요.")
        port, key = (port or "").strip(), (key or "").strip()
        if not re.fullmatch(r"\d{4,5}", port) or not 1024 <= int(port) <= 65535:
            raise Invalid("PIOC 포트는 1024~65535 사이의 숫자입니다.")
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise Invalid("PIOC 설정의 ‘연결’에서 만든 PTAC 키를 그대로 붙여 넣으세요.")
        conf = {"port": int(port), "key": key}
        self._ask(conf, {"kind": "hello", "port": self.port})
        temp = self.path.with_name("link.json.new")
        temp.unlink(missing_ok=True)
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(conf, f)
        os.replace(temp, self.path)
        self.error, self.ok_at = "", now()
        self.bell.set()

    def disconnect(self) -> None:
        with self.sending:
            self.path.unlink(missing_ok=True)
            self.store.x("delete from link_out where state='waiting'")
            self.error, self.ok_at = "", None

    def view(self) -> dict:
        c = self.conf()
        names = {h["id"]: h["name"] for h in self.store.hosts()}
        return {"linked": c is not None, "port": c["port"] if c else 8800, "mine": self.port is not None, "error": self.error, "ok_at": self.ok_at,
                "online": bool(c and self.ok_at and not self.error),
                "waiting": self.store.q("select count(*) n from link_out where state='waiting'")[0]["n"],
                "servers": [(s, names[h]) for s, h in sorted(self.store.setting("servers", {}).items()) if h in names]}

    # -- messages ------------------------------------------------------------------
    def _ask(self, conf: dict, message: dict) -> dict:
        """One signed question. Only an answer signed with our key counts."""
        body = json.dumps({"schema": 1, "source": "PTAC", **message}, ensure_ascii=False).encode()
        stamp = str(int(time.time()))
        con = http.client.HTTPConnection("127.0.0.1", conf["port"], timeout=TIMEOUT)
        try:
            con.request("POST", "/link/v1/access", body, {"Content-Type": "application/json", "X-Link-Time": stamp,
                                                          "X-Link-Sign": sign(conf["key"], stamp, body, "to-pioc")})
            res = con.getresponse()
            raw, seal = res.read(65536), res.getheader("X-Link-Sign") or ""
        except (OSError, http.client.HTTPException):
            raise Unreachable("PIOC에 연결하지 못했습니다. PIOC가 켜져 있는지 확인하세요.") from None
        finally:
            con.close()
        if res.status == 401:
            raise Unreachable("연결 키가 맞지 않습니다. PIOC에서 새 키를 만들어 다시 연결하세요.")
        if not hmac.compare_digest(sign(conf["key"], stamp, raw, "from-pioc").encode(), seal.encode()):
            raise Unreachable("이 포트의 응답을 PIOC로 확인하지 못했습니다. 포트 번호를 확인하세요.")
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or res.status not in (200, 400):
            raise Unreachable("PIOC의 응답을 읽지 못했습니다.")
        if res.status == 400:
            raise Invalid(plain(answer.get("error"), 200) or "PIOC가 요청을 받지 않았습니다.")
        return answer

    def _need(self) -> dict:
        c = self.conf()
        if not c:
            raise Invalid("PIOC가 연결되지 않았습니다. 환경 설정의 ‘PIOC 연결’에서 연결하세요.")
        return c

    def flush(self, hello=False) -> bool:
        """Send what waits, oldest first. Stops when PIOC is away; True when nothing is left."""
        with self.sending:
            conf = self.conf()
            if not conf:
                return False
            try:
                if hello and self.port:
                    self._ask(conf, {"kind": "hello", "port": self.port})
                for row in self.store.q("select * from link_out where state='waiting' order by seq"):
                    try:
                        self._ask(conf, json.loads(row["body"]))
                        state = "sent"
                    except Unreachable:
                        raise
                    except Invalid:
                        state = "refused"
                    self.store.x("update link_out set state=? where seq=?", (state, row["seq"]))
                self.store.x("delete from link_out where state<>'waiting' and julianday(at) < julianday('now', ?)", (f"-{KEEP_DAYS} days",))
                self.error, self.ok_at = "", now()
                return True
            except Invalid as e:
                self.error = str(e)
                return False

    def _queue(self, message: dict) -> None:
        if self.conf():
            self.store.x("insert into link_out(body, at) values(?,?)", (json.dumps(message, ensure_ascii=False), now()))
            self.bell.set()

    # -- work on a ticket --------------------------------------------------------------
    def redeem(self, code: str) -> dict:
        """The code from the browser's address becomes a work item."""
        a = self._ask(self._need(), {"kind": "open", "code": code})
        if not re.fullmatch(r"[0-9a-f]{32}", a.get("work") if isinstance(a.get("work"), str) else "") or type(a.get("ticket")) is not int:
            raise Invalid("PIOC의 응답을 읽지 못했습니다.")
        server = plain(a.get("server"), 64)
        if server:
            hid = self.store.setting("servers", {}).get(server)
        else:       # not about a known server: only this ticket's own last choice
            last = self.store.q("select hid from works where ticket=? and hid is not null order by rowid desc limit 1", (a["ticket"],))
            hid = last[0]["hid"] if last else None
        self.store.x("insert into works(id,ticket,title,rank,server,service,person,hid,created) values(?,?,?,?,?,?,?,?,?)",
                     (a["work"], a["ticket"], plain(a.get("title"), 200), plain(a.get("rank"), 8), server, plain(a.get("service"), 100),
                      plain(a.get("person"), 40), hid if hid and self.store.host(hid) else None, now()))
        return self.work(a["work"])

    def work(self, wid) -> dict | None:
        rows = self.store.q("select * from works where id=?", (wid,)) if isinstance(wid, str) else []
        return rows[0] if rows else None

    def choose(self, w: dict, h: dict) -> None:
        """The user said which registered server this ticket is about."""
        self.store.x("update works set hid=? where id=?", (h["id"], w["id"]))
        if w["server"]:
            self.store.set_setting("servers", {**self.store.setting("servers", {}), w["server"]: h["id"]})

    def guess(self, w: dict) -> int | None:
        """Preselected on the page; the user still confirms it."""
        if w["hid"]:
            return w["hid"]
        same = [h["id"] for h in self.store.hosts() if w["server"] and w["server"].lower() in (h["name"].lower(), h["host"].lower())]
        return same[0] if len(same) == 1 else None

    def opened(self, w: dict, name: str) -> str:
        aid, at = secrets.token_hex(16), now()
        self.store.x("insert into accesses(id,work,name,started) values(?,?,?,?)", (aid, w["id"], name, at))
        self._queue({"kind": "session", "id": aid, "work": w["id"], "state": "opened", "server": name, "at": at})
        return aid

    def closed(self, aid: str, seconds: float, outcome: str) -> None:
        calm = {"ok": "정상 종료", "remote_exit": "정상 종료"}
        for a in self.store.q("select * from accesses where id=? and ended is null", (aid,)):
            self._end(a, seconds, calm.get(outcome) or OUTCOMES.get(outcome, OUTCOMES["error"])[0])

    def _end(self, a, seconds, ending) -> None:
        at = now()
        self.store.x("update accesses set ended=? where id=?", (at, a["id"]))
        self._queue({"kind": "session", "id": a["id"], "work": a["work"], "state": "closed", "server": a["name"], "at": at,
                     "seconds": seconds, "ending": ending})

    def result(self, w: dict, rid, note, done) -> dict:
        """What the technician wrote. Sent now or not at all: the page keeps the text on an error."""
        if not isinstance(rid, str) or not re.fullmatch(r"[0-9a-f]{32}", rid) or type(done) is not bool:
            raise Invalid("요청 형식이 올바르지 않습니다.")
        note = note.strip() if isinstance(note, str) else ""
        if not 5 <= len(note) <= 2000:
            raise Invalid("처리 내용을 5~2000자로 적어 주세요.")
        conf = self._need()
        if not self.flush():      # the connection record comes first
            raise Invalid(self.error or "PIOC에 보내지 못했습니다.")
        answer = self._ask(conf, {"kind": "result", "id": rid, "work": w["id"], "note": note, "done": done})
        if done:
            self.store.x("update works set state='done' where ticket=?", (w["ticket"],))
        return {"status": plain(answer.get("status"), 20)}
