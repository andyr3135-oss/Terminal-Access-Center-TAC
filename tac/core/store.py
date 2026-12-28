"""SQLite store: host profiles, checks, transfers and the audit trail.

No passwords or key contents are stored; a profile keeps only the path of a
private key the user already owns.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
create table if not exists hosts(
  id integer primary key, name text not null, host text not null, port integer not null,
  user text not null, key text, note text default '', created text not null,
  jump_id integer references hosts(id), grp text not null default '', fav integer not null default 0, used text);
create table if not exists checks(
  id integer primary key, host_id integer not null references hosts(id) on delete cascade,
  at text not null, outcome text not null, seconds real, detail text);
create table if not exists transfers(
  id integer primary key, host_id integer not null references hosts(id) on delete cascade,
  direction text not null check(direction in ('upload','download')),
  local text not null, remote text not null, size integer, done integer default 0,
  state text not null, attempts integer default 0, local_sha text, remote_sha text,
  created text not null, updated text not null, message text default '',
  resume integer default 0, kind text not null default 'file', part text, clobber integer not null default 0);
create table if not exists audit(
  id integer primary key, at text not null, action text not null, target text,
  command text, outcome text, seconds real, detail text);
create table if not exists settings(key text primary key, value text not null);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        self.lock = threading.Lock()
        con = sqlite3.connect(self.path, timeout=10)
        try:
            self._migrate(con)
        finally:
            con.close()
        os.chmod(self.path, 0o600)
        self.share()

    @staticmethod
    def _migrate(con):
        """Bring an older TAC database up to date, keeping every row."""
        cols = {r[1] for r in con.execute("pragma table_info(hosts)")}
        if cols and "jump_id" not in cols:
            # Third build: the same address may sit behind different jump
            # hosts, so (host, port, user) alone is no longer unique. SQLite
            # cannot drop a constraint: rebuild the table with foreign keys
            # off so checks and transfers keep pointing at the same ids.
            con.execute("pragma foreign_keys=off")
            with con:
                con.execute("""create table hosts_new(
                    id integer primary key, name text not null, host text not null, port integer not null,
                    user text not null, key text, note text default '', created text not null,
                    jump_id integer references hosts(id))""")
                con.execute("insert into hosts_new(id,name,host,port,user,key,note,created) "
                            "select id,name,host,port,user,key,note,created from hosts")
                con.execute("drop table hosts")
                con.execute("alter table hosts_new rename to hosts")
            con.execute("pragma foreign_keys=on")
        with con:
            con.executescript(SCHEMA)
            con.execute("create unique index if not exists hosts_route on hosts(host, port, user, coalesce(jump_id, 0))")
            # Fourth build: groups, favourites, last use, safe overwrite.
            for table, name, kind in (("hosts", "grp", "text not null default ''"), ("hosts", "fav", "integer not null default 0"),
                                      ("hosts", "used", "text"), ("transfers", "part", "text"),
                                      ("transfers", "clobber", "integer not null default 0")):
                if name not in {r[1] for r in con.execute(f"pragma table_info({table})")}:
                    con.execute(f"alter table {table} add column {name} {kind}")
            tcols = {r[1] for r in con.execute("pragma table_info(transfers)")}
            if "resume" not in tcols:  # second build
                con.execute("alter table transfers add column resume integer default 0")
            if "kind" not in tcols:    # third build: folder transfers
                con.execute("alter table transfers add column kind text not null default 'file'")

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
            hid = self.x("insert into hosts(name,host,port,user,key,note,created,jump_id,grp) values(?,?,?,?,?,?,?,?,?)",
                         (f["name"], f["host"], f["port"], f["user"], f.get("key"), f.get("note", ""), now(),
                          f.get("jump_id"), f.get("grp", "")))
        except sqlite3.IntegrityError:
            from .ssh import Invalid
            raise Invalid("같은 호스트·포트·사용자·경유 조합이 이미 등록되어 있습니다.") from None
        self.share()
        return hid

    def share(self) -> None:
        """servers.json: the registered servers, for PLAC on the same PC to watch.
        Paths of keys only. PLAC also reads the known_hosts file next to it."""
        rows = self.q("select id, name, host, port, user, key, jump_id from hosts order by id")
        by_id = {r["id"]: r for r in rows}
        out = [{**{k: r[k] for k in ("id", "name", "host", "port", "user", "key")}, "jump": r["jump_id"] if r["jump_id"] in by_id else None,
                "alias": self.target(r).known_name if r["jump_id"] in by_id else None}
               for r in rows if not r["jump_id"] or r["jump_id"] in by_id]
        fd, temp = tempfile.mkstemp(prefix="servers.", dir=self.path.parent)      # 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"schema": 1, "servers": out}, f, ensure_ascii=False)
            os.replace(temp, self.path.parent / "servers.json")
        except BaseException:
            os.unlink(temp)
            raise

    def find_host(self, host, port, user, jump_id=None):
        rows = self.q("select * from hosts where host=? and port=? and user=? and coalesce(jump_id,0)=?",
                      (host, port, user, jump_id or 0))
        return rows[0] if rows else None

    def routed_through(self, hid: int):
        """Hosts that use this one as their jump host."""
        return self.q("select * from hosts where jump_id=? order by name", (hid,))

    def jump_choices(self, exclude: int | None = None):
        """Hosts that can serve as a jump: direct ones (one hop only)."""
        return [h for h in self.q("select * from hosts where jump_id is null order by name") if h["id"] != exclude]

    def target(self, h):
        """Target for a host row, with its jump host resolved."""
        from .ssh import Invalid, Target
        jump = None
        if h.get("jump_id"):
            j = self.host(h["jump_id"])
            if not j:
                raise Invalid("경유 호스트가 삭제되었습니다. 대상 화면에서 경유를 다시 고르세요.")
            jump = Target(j["host"], j["port"], j["user"], j["key"])
        return Target(h["host"], h["port"], h["user"], h["key"], jump)

    def update_host(self, hid: int, **f):
        allowed = {k: v for k, v in f.items() if k in ("name", "host", "port", "user", "key", "note", "jump_id", "grp", "fav")}
        if allowed:
            cols = ",".join(f"{k}=?" for k in allowed)
            try:
                self.x(f"update hosts set {cols} where id=?", (*allowed.values(), hid))
            except sqlite3.IntegrityError:
                from .ssh import Invalid
                raise Invalid("같은 호스트·포트·사용자·경유 조합이 이미 등록되어 있습니다.") from None
            self.share()

    def touch_host(self, hid: int):
        self.x("update hosts set used=? where id=?", (now(), hid))

    def groups(self) -> list[str]:
        return [r["grp"] for r in self.q("select distinct grp from hosts where grp<>'' order by grp")]

    # settings: small JSON values
    def setting(self, key: str, default=None):
        rows = self.q("select value from settings where key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_setting(self, key: str, value) -> None:
        self.x("insert into settings(key,value) values(?,?) on conflict(key) do update set value=excluded.value",
               (key, json.dumps(value, ensure_ascii=False)))

    def delete_host(self, hid: int):
        self.x("delete from hosts where id=?", (hid,))
        self.share()

    def add_check(self, hid, outcome, seconds, detail):
        self.x("insert into checks(host_id,at,outcome,seconds,detail) values(?,?,?,?,?)",
               (hid, now(), outcome, seconds, detail[-2000:]))

    def checks(self, hid, limit=10):
        return self.q("select * from checks where host_id=? order by id desc limit ?", (hid, limit))

    # transfers
    def add_transfer(self, **f) -> int:
        t = now()
        return self.x("""insert into transfers(host_id,direction,local,remote,size,state,created,updated,kind,part,clobber)
                         values(?,?,?,?,?,?,?,?,?,?,?)""",
                      (f["host_id"], f["direction"], f["local"], f["remote"], f.get("size"), "ready", t, t,
                       f.get("kind", "file"), f.get("part"), 1 if f.get("clobber") else 0))

    def update_transfer(self, tid, **f):
        f["updated"] = now()
        cols = ",".join(f"{k}=?" for k in f)
        self.x(f"update transfers set {cols} where id=?", (*f.values(), tid))

    def drop_transfer(self, tid):
        self.x("delete from transfers where id=?", (tid,))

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
