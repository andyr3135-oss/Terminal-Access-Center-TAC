"""JSON routes for the workspace and the two-pane file view.

Every answer is JSON, also for errors: {"error": text} with status 400.
The rules (paths, names, host keys) live in tac.core; nothing here runs a
command by itself.
"""
from __future__ import annotations

import base64
import secrets
import shutil
from pathlib import Path

from flask import Response, abort, jsonify, request, url_for

from tac.core.link import look_command
from tac.core import local, prefs, remote, sessions, ssh
from tac.core.ssh import Invalid
from tac.core.transfer import CONFLICTS, STATES, UNSAFE, Skipped

LIVE = ("ready", "queued", "running", "verifying")
PICKS = 200          # entries one copy or delete request may name


class NeedsHost(Invalid):
    """The host page has to be visited first (key, route)."""


def register(app, ctx):
    store, known, manager, terms, home, data = ctx.store, ctx.known, ctx.manager, ctx.terms, ctx.home, ctx.data

    @app.errorhandler(Invalid)
    def invalid(e):
        return jsonify(error=str(e)), 400

    def body() -> dict:
        got = request.get_json(silent=True)
        return got if isinstance(got, dict) else {}

    def text(value, default="") -> str:
        return value if isinstance(value, str) else default

    def names(value) -> list[str]:
        if not isinstance(value, list) or not value or len(value) > PICKS or not all(isinstance(n, str) for n in value):
            raise Invalid(f"항목을 1~{PICKS}개 고르세요.")
        return value

    # -- hosts ------------------------------------------------------------
    def host_json(h, by_id) -> dict:
        jump = by_id.get(h["jump_id"])
        return {"id": h["id"], "name": h["name"], "addr": f"{h['user']}@{h['host']}" + (f":{h['port']}" if h["port"] != 22 else ""),
                "group": h["grp"], "fav": bool(h["fav"]), "used": h["used"], "note": h["note"] or "",
                "jump": jump["name"] if jump else None, "outcome": h["last_outcome"], "seconds": h["last_seconds"],
                "key": Path(h["key"]).name if h["key"] else None}

    def host_list() -> list[dict]:
        rows = store.hosts()
        by_id = {h["id"]: h for h in rows}
        return sorted((host_json(h, by_id) for h in rows), key=lambda h: (h["group"] == "", h["group"].lower(), h["name"].lower()))

    def session_json(s) -> dict:
        return {"sid": s.id, "hid": s.hid, "label": s.label, "work": s.work}

    def work_json(w) -> dict:
        return {**{k: w[k] for k in ("id", "ticket", "title", "rank", "service", "hid", "state")},
                "check": look_command(w["service"]),
                "url": url_for("ticket_server", wid=w["id"])}

    def workspace_state() -> dict:
        works = store.q("select * from works where julianday(created) > julianday('now', '-7 days') order by rowid desc limit 100")
        return {"works": [work_json(w) for w in works], "hosts": host_list(), "sessions": [session_json(s) for s in terms.live(ctx.owner())], "prefs": prefs.load(store)}

    ctx.host_list, ctx.workspace_state = host_list, workspace_state

    @app.get("/api/hosts")
    def api_hosts():
        return jsonify(hosts=host_list())

    @app.post("/api/hosts/<int:hid>/fav")
    def api_fav(hid):
        h = ctx.host_or_404(hid)
        store.update_host(hid, fav=0 if h["fav"] else 1)
        return jsonify(hosts=host_list())

    @app.post("/api/hosts/<int:hid>/group")
    def api_group(hid):
        h = ctx.host_or_404(hid)
        group = sessions.group_name(text(body().get("group")))
        store.update_host(hid, grp=group)
        store.log("그룹 이동", h["name"], "", "ok", detail=group or "그룹 없음")
        return jsonify(hosts=host_list())

    @app.post("/api/hosts/<int:hid>/delete")
    def api_delete(hid):
        ctx.delete_host(ctx.host_or_404(hid))
        return jsonify(hosts=host_list())

    # -- terminals --------------------------------------------------------
    def size(b) -> tuple[int, int]:
        c, r = b.get("cols"), b.get("rows")
        return (c if isinstance(c, int) else 110), (r if isinstance(r, int) else 32)

    @app.post("/api/sessions")
    def api_open():
        b = body()
        h = ctx.host_or_404(b.get("hid") if isinstance(b.get("hid"), int) else 0)
        work = ctx.link.work(b.get("work"))
        try:
            s = ctx.open_shell(h, "shell", *size(b), work=work)
        except NeedsHost as e:
            return jsonify(error=str(e), url=url_for("host", hid=h["id"]) + "#hostkey"), 409
        return jsonify(session_json(s))

    @app.post("/api/connect")
    def api_connect():
        """user@host[:port] typed on the start tab."""
        user, hostname, port = remote.parse_quick(text(body().get("address")))
        found = store.find_host(hostname, port, user, None)
        hid = found["id"] if found else ctx.quick_add(user, hostname, port, None, None)
        h = store.host(hid)
        if not ssh.known(known, ctx.target(h)):
            ctx.start_scan(hid, h)
            return jsonify(hid=hid, url=url_for("host", hid=hid) + "#hostkey", hosts=host_list())
        return jsonify(hid=hid, hosts=host_list())

    @app.post("/api/works/<wid>/result")
    def api_result(wid):
        w, b = ctx.link.work(wid) or abort(404), body()
        got = ctx.link.result(w, b.get("id"), b.get("note"), b.get("done"))
        store.log("PIOC 해결 보고" if b["done"] else "PIOC 작업 메모", f"#{w['ticket']:04d}", "", "ok")
        return jsonify(got)

    @app.post("/term/poll")
    def term_poll():
        b = body()
        asked = b.get("wants")
        if not isinstance(asked, dict) or len(asked) > 64:
            abort(400)
        wants, gone = [], []
        for sid, pos in asked.items():
            s = terms.get(sid, ctx.owner())
            if s and isinstance(pos, int) and not isinstance(pos, bool):
                wants.append((s, pos))
            else:
                gone.append(sid)
        wait = b.get("wait", 20)
        wait = min(max(wait, 0), 25) if isinstance(wait, (int, float)) else 20
        out = {}
        for s, chunk, pos, ended in terms.poll(wants, 0 if gone else wait) if wants else []:
            end = s.outcome if ended else None
            out[s.id] = {"data": base64.b64encode(chunk).decode(), "pos": pos, "closed": ended, "code": s.code if ended else None,
                         "outcome": end, "title": ssh.OUTCOMES[end][0] if end else None,
                         "advice": ssh.OUTCOMES[end][1] if end and end != "ok" else None}
        return jsonify(items=out, gone=gone)

    # -- settings ---------------------------------------------------------
    @app.post("/api/prefs")
    def api_prefs():
        return jsonify(prefs=prefs.save(store, body()))

    # -- files on both sides ----------------------------------------------
    @app.get("/api/local")
    def api_local():
        return jsonify(local.listdir(home, data, request.args.get("path", "")))

    @app.post("/api/local/<action>")
    def api_local_change(action):
        b = body()
        cwd = text(b.get("cwd"))
        if action == "mkdir":
            local.mkdir(home, data, cwd, text(b.get("name")))
            store.log("이 PC 폴더 생성", "이 PC", "", "ok", detail=f"{cwd}/{text(b.get('name')).strip()}")
        elif action == "rename":
            local.rename(home, data, cwd, text(b.get("name")), text(b.get("new")))
            store.log("이 PC 이름 변경", "이 PC", "", "ok", detail=f"{cwd}: {b['name']} → {b['new'].strip()}")
        elif action == "delete":
            res = local.trash(home, data, cwd, names(b.get("names")))
            store.log("이 PC 휴지통으로", "이 PC", ssh.display(res.argv), "ok", res.seconds)
        else:
            abort(404)
        return jsonify(ok=True)

    @app.get("/api/hosts/<int:hid>/ls")
    def api_ls(hid):
        h = ctx.host_or_404(hid)
        reason = ctx.jump_unready(h)
        if reason:
            raise Invalid(reason)
        cwd, entries, res, cut = remote.listdir(ctx.target(h), known, request.args.get("path", ""))
        return jsonify(cwd=cwd, parent=None if cwd == "/" else remote.parent(cwd), cut=cut, command=ssh.display(res.argv),
                       items=[{"name": e.name, "kind": e.kind, "size": e.size, "mtime": int(e.mtime), "link": bool(e.link),
                               "mode": e.mode, "ok": e.safe and (e.kind == "file" or (e.kind == "dir" and not e.link))}
                              for e in entries])

    @app.post("/api/hosts/<int:hid>/files/<action>")
    def api_remote_change(hid, action):
        h = ctx.host_or_404(hid)
        t, b = ctx.target(h), body()
        cwd = text(b.get("cwd"))
        if action == "mkdir":
            res = remote.done(remote.mkdir(t, known, cwd, text(b.get("name"))), "폴더를 만들지 못했습니다")
            label = "원격 폴더 생성"
        elif action == "rename":
            res, label = remote.rename(t, known, cwd, text(b.get("name")), text(b.get("new"))), "원격 이름 변경"
        elif action == "delete":
            res, label = remote.delete(t, known, cwd, names(b.get("names"))), "원격 삭제"
        else:
            abort(404)
        store.log(label, h["name"], ssh.display(res.argv), "ok", res.seconds)
        return jsonify(ok=True)

    def start(make, name) -> dict:
        """One queued transfer; a taken name is reported so the page can ask."""
        try:
            tid = make()
        except Skipped as e:
            return {"name": name, "skipped": str(e)}
        except Invalid as e:
            return {"name": name, "error": str(e), "taken": "같은 이름이 있습니다" in str(e)}
        try:
            manager.start(tid)
        except Invalid as e:
            return {"name": name, "tid": tid, "error": str(e)}
        return {"name": name, "tid": tid}

    def conflict(value) -> str:
        return value if value in CONFLICTS else "ask"

    @app.post("/api/hosts/<int:hid>/copy")
    def api_copy(hid):
        """Copy picked entries between the two folders on screen."""
        h, b = ctx.host_or_404(hid), body()
        here, there, how = text(b.get("local")), text(b.get("remote")), conflict(b.get("conflict"))
        folder = local.folder(home, data, here)
        up = b.get("direction") == "upload"
        if not there.startswith("/"):
            raise Invalid("원격 폴더를 다시 여세요.")
        out = []
        for name in names(b.get("names")):
            if up:
                make = lambda: manager.create(h, "upload", str(local.child(home, data, here, name)), remote.child(there, name), how)
            else:
                make = lambda: manager.create(h, "download", "", remote.child(there, name), how, into=folder)
            out.append(start(make, name))
        return jsonify(items=out)

    @app.post("/hosts/<int:hid>/files/put")
    def files_put(hid):
        """Files dropped from the desktop onto the remote folder."""
        h = ctx.host_or_404(hid)
        cwd, out = request.form.get("cwd", ""), []
        for f in request.files.getlist("file")[:50]:
            name = Path(f.filename or "").name
            if not name or UNSAFE.search(name) or name in (".", ".."):
                out.append({"name": name or "(이름 없음)", "error": "이름에 따옴표, 역슬래시, * ? [ ] 가 있으면 보낼 수 없습니다."})
                continue
            box = manager.uploads() / secrets.token_hex(6)
            box.mkdir(mode=0o700)
            f.save(box / name)
            got = start(lambda: manager.create_staged(h, box / name, remote.join(cwd, name), conflict(request.form.get("conflict"))), name)
            if "tid" not in got:
                shutil.rmtree(box, ignore_errors=True)
            out.append(got)
        started = sum("tid" in x for x in out)
        if started:
            store.log("브라우저 업로드 접수", h["name"], "", "ok", detail=f"{started}개 → {cwd}")
        return jsonify(items=out)

    @app.post("/hosts/<int:hid>/files/putdir")
    def files_putdir(hid):
        """Folder picked in the browser: each part arrives with its relative
        path ('photos/2024/a.jpg'); TAC rebuilds the tree, then sends it."""
        h = ctx.host_or_404(hid)
        cwd = request.form.get("cwd", "")
        files, rels = request.files.getlist("file"), request.form.getlist("rel")
        if not files or len(files) != len(rels):
            raise Invalid("폴더 목록을 받지 못했습니다. 다시 선택하세요.")
        if len(files) > 5000:
            raise Invalid("폴더 안 파일이 5000개를 넘습니다. 나눠서 올리세요.")
        parts = [remote.safe_rel(r) for r in rels]
        tops = {p[0] for p in parts}
        if len(tops) != 1 or any(len(p) < 2 for p in parts):
            raise Invalid("폴더 하나를 골라 주세요.")
        top = tops.pop()
        box = manager.uploads() / secrets.token_hex(6)
        kept = False
        try:
            box.mkdir(mode=0o700)
            for f, p in zip(files, parts):
                dest = box.joinpath(*p)
                dest.parent.mkdir(parents=True, exist_ok=True)
                f.save(dest)
            got = start(lambda: manager.create_staged(h, box / top, remote.join(cwd, top), conflict(request.form.get("conflict"))), top)
            kept = "tid" in got
        finally:
            if not kept:
                shutil.rmtree(box, ignore_errors=True)
        if kept:
            store.log("브라우저 폴더 업로드 접수", h["name"], "", "ok", detail=f"{top} · 파일 {len(files)}개 → {cwd}")
        return jsonify(items=[got])

    # -- transfers --------------------------------------------------------
    @app.get("/api/transfers")
    def api_transfers():
        """Recent transfers of one host, with live figures for running ones."""
        out = []
        for row in store.transfers(request.args.get("hid", type=int), 12):
            moving = row["state"] == "running"
            done = manager.progress(row) if moving else row["done"]
            speed, left = manager.rate(row["id"], row["size"], done) if moving else (None, None)
            save = row["state"] == "verified" and row["direction"] == "download" and manager.downloads().resolve() in Path(row["local"]).parents
            out.append({"id": row["id"], "up": row["direction"] == "upload", "folder": row["kind"] == "folder",
                        "name": row["remote"].rsplit("/", 1)[-1], "state": row["state"], "label": STATES[row["state"]],
                        "live": row["state"] in LIVE, "done": done, "size": row["size"], "speed": speed, "left": left,
                        "message": row["message"], "url": url_for("transfer", tid=row["id"]),
                        "save": url_for("transfer_file", tid=row["id"]) if save else None})
        return jsonify(items=out)

    @app.post("/api/transfers/<int:tid>/<action>")
    def api_transfer_action(tid, action):
        row = store.transfer(tid) or abort(404)
        if action == "cancel":
            manager.cancel(tid)
        elif action == "resume":
            manager.start(tid, resume=True)
        elif action == "discard":
            manager.discard(tid)
            store.log("전송 기록 삭제", row["host_name"], "", "ok", detail=row["remote"])
        else:
            abort(404)
        return jsonify(ok=True)

    # -- sessions out -----------------------------------------------------
    @app.get("/hosts/export")
    def export_hosts():
        store.log("대상 내보내기", "", "", "ok", detail=f"{len(store.hosts())}개")
        return Response(sessions.to_config(store.hosts(), home), mimetype="text/plain; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=ptac-hosts.config"})
