"""SQLite store: host profiles, checks, transfers and the audit trail.

No passwords or key contents are stored; a profile keeps only the path of a
private key the user already owns.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
create table if not exists hosts(
  id integer primary key, name text not null, host text not null, port integer not null,
  user text not null, key text, note text default '', created text not null,
  unique(host, port, user));
create table if not exists checks(
  id integer primary key, host_id integer not null references hosts(id) on delete cascade,
  at text not null, outcome text not null, seconds real, detail text);
create table if not exists transfers(
  id integer primary key, host_id integer not null references hosts(id) on delete cascade,
  direction text not null check(direction in ('upload','download')),
  local text not null, remote text not null, size integer, done integer default 0,
  state text not null, attempts integer default 0, local_sha text, remote_sha text,
  created text not null, updated text not null, message text default '');
create table if not exists audit(
  id integer primary key, at text not null, action text not null, target text,
  command text, outcome text, seconds real, detail text);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        self.lock = threading.Lock()
        with self.db() as db:
            db.executescript(SCHEMA)
            cols = {r[1] for r in db.execute("pragma table_info(transfers)")}
            if "resume" not in cols:  # added in the second build
                db.execute("alter table transfers add column resume integer default 0")
        os.chmod(self.path, 0o600)

    def db(self):
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("pragma foreign_keys=on")
        return con

    def q(self, sql, args=()):
        with self.lock, self.db() as db:
            return [dict(r) for r in db.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock, self.db() as db:
            cur = db.execute(sql, args)
            return cur.lastrowid

    # hosts
    def hosts(self):
        return self.q("""select h.*, c.outcome last_outcome, c.at last_at, c.seconds last_seconds
                         from hosts h left join checks c on c.id = (select max(id) from checks where host_id=h.id)
                         order by h.name""")

    def host(self, hid: int):
        rows = self.q("select * from hosts where id=?", (hid,))
        return rows[0] if rows else None

    def add_host(self, **f) -> int:
        try:
            return self.x("insert into hosts(name,host,port,user,key,note,created) values(?,?,?,?,?,?,?)",
                          (f["name"], f["host"], f["port"], f["user"], f.get("key"), f.get("note", ""), now()))
        except sqlite3.IntegrityError:
            from .ssh import Invalid
            raise Invalid("같은 호스트·포트·사용자 조합이 이미 등록되어 있습니다.") from None

    def update_host(self, hid: int, **f):
        allowed = {k: v for k, v in f.items() if k in ("name", "key", "note")}
        if allowed:
            cols = ",".join(f"{k}=?" for k in allowed)
            self.x(f"update hosts set {cols} where id=?", (*allowed.values(), hid))

    def delete_host(self, hid: int):
        self.x("delete from hosts where id=?", (hid,))

    def add_check(self, hid, outcome, seconds, detail):
        self.x("insert into checks(host_id,at,outcome,seconds,detail) values(?,?,?,?,?)",
               (hid, now(), outcome, seconds, detail[-2000:]))

    def checks(self, hid, limit=10):
        return self.q("select * from checks where host_id=? order by id desc limit ?", (hid, limit))

    # transfers
    def add_transfer(self, **f) -> int:
        t = now()
        return self.x("""insert into transfers(host_id,direction,local,remote,size,state,created,updated)
                         values(?,?,?,?,?,?,?,?)""",
                      (f["host_id"], f["direction"], f["local"], f["remote"], f.get("size"), "ready", t, t))

    def update_transfer(self, tid, **f):
        f["updated"] = now()
        cols = ",".join(f"{k}=?" for k in f)
        self.x(f"update transfers set {cols} where id=?", (*f.values(), tid))

    def transfer(self, tid):
        rows = self.q("select t.*, h.name host_name from transfers t join hosts h on h.id=t.host_id where t.id=?", (tid,))
        return rows[0] if rows else None

    def transfers_in(self, states, oldest=False):
        marks = ",".join("?" * len(states))
        return self.q(f"select * from transfers where state in ({marks}) order by id {'asc' if oldest else 'desc'}", tuple(states))

    def transfers(self, hid=None, limit=50):
        if hid:
            return self.q("select t.*, h.name host_name from transfers t join hosts h on h.id=t.host_id where host_id=? order by t.id desc limit ?", (hid, limit))
        return self.q("select t.*, h.name host_name from transfers t join hosts h on h.id=t.host_id order by t.id desc limit ?", (limit,))

    # audit
    def log(self, action, target, command, outcome, seconds=None, detail=""):
        self.x("insert into audit(at,action,target,command,outcome,seconds,detail) values(?,?,?,?,?,?,?)",
               (now(), action, target, command, outcome, seconds, detail[-2000:] if isinstance(detail, str) else json.dumps(detail)))

    def audit(self, limit=100):
        return self.q("select * from audit order by id desc limit ?", (limit,))
