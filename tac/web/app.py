"""TAC web console: host profiles, host keys, access checks, SFTP, audit.

Loopback only. A one-time launch token printed by run.sh opens a session;
every POST carries a CSRF token. No route runs a shell: actions go through
tac.core with argv lists.
"""
from __future__ import annotations

import base64
import hmac
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from tac.core import prefs, remote, sessions, ssh
from tac.core.link import Link, target_name
from tac.core.ssh import Invalid, Target
from tac.core.store import Store
from tac.core.terminal import Terminals
from tac.core.transfer import STATES, Manager
from tac.web import api

PENDING_LIMIT = 8
UPLOAD_LIMIT = 4 << 30      # one browser upload request, bytes
IMPORT_LIMIT = 8 << 20      # session files to import, bytes


def data_dir() -> Path:
    return Path(os.environ.get("TAC_DATA_DIR") or Path.home() / ".local/state/tac")


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.add_template_filter(target_name)
    cfg = {"DATA_DIR": data_dir(), "HOME": Path.home(), "LAUNCH_TOKEN": secrets.token_urlsafe(24),
           "TERMINAL": True, "LIMIT_KBIT": int(os.environ.get("TAC_SFTP_LIMIT_KBIT") or 0) or None}
    cfg.update(config or {})
    data = Path(cfg["DATA_DIR"])
    app.config.update(cfg, SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_NAME="ptac_session", SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=64 * 1024)
    store = Store(data / "tac.sqlite3")
    known = data / "known_hosts"
    manager = Manager(store, known, Path(cfg["HOME"]), data, cfg["LIMIT_KBIT"])
    terms = Terminals()
    link = Link(store, data)
    app.extensions["tac"] = {"store": store, "known": known, "manager": manager, "terms": terms, "link": link}
    pending: dict[str, dict] = {}
    home = Path(cfg["HOME"])

    def target(h) -> Target:
        return store.target(h)

    def jump_field(value, hid=None) -> int | None:
        """Validated jump host id from a form ('' = connect directly)."""
        if not value:
            return None
        try:
            jid = int(value)
        except ValueError:
            raise Invalid("경유 호스트를 다시 고르세요.") from None
        if jid not in {j["id"] for j in store.jump_choices(exclude=hid)}:
            raise Invalid("경유 호스트는 직접 접속하는 등록 대상 중에서 고릅니다(한 단계만 지원).")
        if hid and store.routed_through(hid):
            raise Invalid("이 대상은 다른 대상의 경유 호스트로 쓰이고 있어 자신은 경유를 둘 수 없습니다.")
        return jid

    def jump_unready(h) -> str | None:
        """Reason a jumped target cannot be reached yet, or None."""
        if not h.get("jump_id"):
            return None
        j = store.host(h["jump_id"])
        if not j:
            return "경유 호스트가 삭제되었습니다. 경유를 다시 고르세요."
        if not ssh.known(known, target(j)):
            return f"경유 호스트 ‘{j['name']}’의 호스트 키를 먼저 확인하고 등록하세요."
        return None

    def host_or_404(hid):
        h = store.host(hid)
        if not h:
            abort(404)
        return h

    # -- session & csrf ---------------------------------------------------
    def owner() -> str:
        return session.get("csrf", "")

    @app.before_request
    def guard():
        if request.endpoint in ("static", "enter"):
            return
        if not session.get("in"):
            if request.path.startswith(("/term/", "/api/")) and request.endpoint != "term_page":
                return jsonify(error="locked"), 401
            return render_template("locked.html", again=request.path if request.endpoint == "from_pioc" else None), 401
        if request.endpoint in ("files_put", "files_putdir"):
            request.max_content_length = UPLOAD_LIMIT
            # A folder sends a file part and a path field per file.
            request.max_form_parts = 2 * 5000 + 20
        if request.endpoint == "import_files":
            request.max_content_length = IMPORT_LIMIT
            request.max_form_parts = 2 * sessions.FILES + 20
        if request.method == "POST":
            sent = request.form.get("csrf") or request.headers.get("X-CSRF", "")
            if not hmac.compare_digest(sent, session.get("csrf", "")):
                abort(400)

    @app.after_request
    def headers(res):
        # xterm.js writes its measured cell sizes into <style> elements, so the
        # terminal page alone allows inline styles. Scripts stay 'self' only.
        style = "'self' 'unsafe-inline'" if request.endpoint == "work" else "'self'"
        res.headers.update({
            "Content-Security-Policy": f"default-src 'self'; script-src 'self'; style-src {style}; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Cache-Control": "private, max-age=604800" if request.path.startswith("/static/vendor/fonts/") else "no-store"})
        return res

    @app.get("/enter/<token>")
    def enter(token):
        if not hmac.compare_digest(token, app.config["LAUNCH_TOKEN"]):
            abort(403)
        session.clear()
        session.update({"in": True, "csrf": secrets.token_urlsafe(24)})
        return redirect(url_for("work"))

    @app.context_processor
    def common():
        live = terms.live(owner()) if session.get("in") else []
        return {"csrf": session.get("csrf", ""), "OUTCOMES": ssh.OUTCOMES, "STATES": STATES,
                "nav": request.endpoint, "display": ssh.display, "all_hosts": ctx.host_list,
                "live_terms": live, "live": {s.hid for s in live}}

    # -- pages ------------------------------------------------------------
    @app.get("/")
    def index():
        hosts = store.hosts()
        transfers = store.transfers(limit=8)
        counts = {"hosts": len(hosts),
                  "ok": sum(1 for h in hosts if h["last_outcome"] == "ok"),
                  "problem": sum(1 for h in hosts if h["last_outcome"] not in (None, "ok")),
                  "unchecked": sum(1 for h in hosts if h["last_outcome"] is None),
                  "transfers": sum(1 for t in transfers if t["state"] in ("running", "interrupted", "mismatch", "failed"))}
        return render_template("index.html", hosts=ctx.host_list(), transfers=transfers, counts=counts, audit=store.audit(6),
                               jumps=store.jump_choices(), keys=remote.keys(home))

    def start_scan(hid, h) -> bool:
        """Fetch host keys and park them for confirmation. False = no keys."""
        t = target(h)
        reason = jump_unready(h)
        if reason:
            flash(reason, "error")
            return False
        lines, res = ssh.scan(t, known)
        if not lines:
            if t.jump:
                # The scan through the jump is itself an ssh attempt.
                probe = res
                outcome = res.outcome if res.outcome not in ("ok", "hostkey_unknown", "auth") else "error"
            else:
                # ssh-keyscan is silent about the reason; one ssh attempt classifies it.
                probe = ssh.check(t, known)
                outcome = probe.outcome if probe.outcome not in ("ok", "hostkey_unknown") else "error"
                probe.seconds += res.seconds
            store.log("호스트 키 조회", h["name"], ssh.display(res.argv), outcome, probe.seconds, probe.stderr)
            title, text = ssh.OUTCOMES[outcome]
            via = f" (경유 {t.jump.label} 포함 경로)" if t.jump else ""
            flash(f"호스트 키를 받지 못했습니다 · {title}{via}. {text}", "error")
            return False
        store.log("호스트 키 조회", h["name"], ssh.display(res.argv), "ok", res.seconds, res.stderr)
        session[f"scan-{hid}"] = park({"hid": hid, "lines": lines, "prints": ssh.fingerprints(lines),
                                       "command": ssh.display(res.argv), "mine": remote.local_known(home, t, lines)})
        return True

    def quick_add(user, hostname, port, key, jid) -> int:
        name = hostname if port == 22 else f"{hostname}:{port}"
        if jid:
            name = f"{name} · {store.host(jid)['name']} 경유"
        hid = store.add_host(name=name[:40], host=hostname, port=port, user=user, key=key, note="", jump_id=jid)
        store.log("대상 등록", name, "", "ok", detail=target(store.host(hid)).route)
        return hid

    @app.post("/connect")
    def quick():
        """One line → registered target with its host key fingerprint on screen."""
        try:
            user, hostname, port = remote.parse_quick(request.form.get("address", ""))
            key = ssh.check_key(request.form.get("key"), home)
            jid = jump_field(request.form.get("jump_id"))
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("index"))
        found = store.find_host(hostname, port, user, jid)
        if found:
            hid = found["id"]
            if key and key != found["key"]:
                store.update_host(hid, key=key)
        else:
            try:
                hid = quick_add(user, hostname, port, key, jid)
            except Invalid as e:
                flash(str(e), "error")
                return redirect(url_for("index"))
        h = store.host(hid)
        if ssh.known(known, target(h)):
            return redirect(url_for("host", hid=hid))
        start_scan(hid, h)
        return redirect(url_for("host", hid=hid) + "#hostkey")

    # -- import: ~/.ssh/config or picked files → preview → chosen entries -----
    def import_view(found, left, source, token):
        """Mark what is already registered, by address or by name."""
        hosts = store.hosts()
        places = {(h["host"], h["port"], h["user"]) for h in hosts}
        titles = {h["name"] for h in hosts}
        rows = [{**f, "i": i, "dup": (f["host"], f["port"], f["user"]) in places, "same_name": f["name"] in titles}
                for i, f in enumerate(found)]
        return render_template("import.html", rows=rows, left=left, source=source, token=token)

    def park(item) -> str:
        token = secrets.token_urlsafe(12)
        while len(pending) >= PENDING_LIMIT:
            pending.pop(next(iter(pending)))
        pending[token] = item
        return token

    @app.get("/hosts/import")
    def import_config():
        found = remote.import_config(home)
        return import_view(found, [], "~/.ssh/config", park({"owner": owner(), "import": found, "source": "~/.ssh/config"}))

    @app.post("/hosts/import/files")
    def import_files():
        files = request.files.getlist("file")
        rels = request.form.getlist("rel")
        named = [(rels[i] if len(rels) == len(files) else f.filename or "", f.read()) for i, f in enumerate(files) if f.filename]
        if not named:
            flash("가져올 파일을 고르세요.", "error")
            return redirect(url_for("import_config"))
        try:
            found, left = sessions.read_files(named, home)
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("import_config"))
        source = f"선택한 파일 {len(named)}개"
        return import_view(found, left, source, park({"owner": owner(), "import": found, "source": source}))

    @app.post("/hosts/import")
    def import_hosts():
        plan = pending.get(request.form.get("token", ""))
        if not plan or "import" not in plan or plan["owner"] != owner():
            flash("미리보기가 만료되었습니다. 다시 불러오세요.", "error")
            return redirect(url_for("import_config"))
        pending.pop(request.form["token"])
        picked, update = set(request.form.getlist("pick")), request.form.get("dup") == "update"
        added, changed, ids = 0, 0, {}
        for i, item in enumerate(plan["import"]):
            if str(i) not in picked:
                continue
            found = [h for h in store.hosts() if (h["host"], h["port"], h["user"]) == (item["host"], item["port"], item["user"])]
            if found:
                if update:
                    store.update_host(found[0]["id"], name=item["name"], grp=item["grp"] or found[0]["grp"],
                                      key=item["key"] or found[0]["key"])
                    changed += 1
                continue
            ids[item["name"]] = store.add_host(name=item["name"], host=item["host"], port=item["port"], user=item["user"],
                                               key=item["key"], note=f"{plan['source']}에서 가져옴", grp=item["grp"])
            store.log("대상 가져오기", item["name"], "", "ok", detail=Target(item["host"], item["port"], item["user"]).label)
            added += 1
        # ProxyJump names another Host block: link it once both exist.
        wanted = {f["name"]: f["jump"] for f in plan["import"] if f["jump"] and f["name"] in ids}
        by_name = {h["name"]: h for h in store.hosts()}
        for name, via in wanted.items():
            j = by_name.get(via)
            if j and not j["jump_id"] and j["id"] != ids[name] and not store.routed_through(ids[name]):
                store.update_host(ids[name], jump_id=j["id"])
                store.log("경유 연결", name, "", "ok", detail=f"ProxyJump {via}")
        said = [f"{added}개를 새로 가져왔습니다" if added else "", f"{changed}개를 갱신했습니다" if changed else ""]
        flash(" · ".join(filter(None, said)) + ". 새 대상은 처음 접속할 때 호스트 키를 확인합니다." if added or changed
              else "가져온 대상이 없습니다. 이미 등록된 대상은 건너뜁니다.", "ok" if added or changed else "error")
        return redirect(url_for("index"))

    @app.post("/keys/new")
    def new_key():
        hid = request.form.get("hid", type=int)
        try:
            path, res = remote.make_key(home)
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid) if hid else url_for("index"))
        store.log("키 생성", path.name, ssh.display(res.argv), "ok", res.seconds)
        if hid and store.host(hid):
            store.update_host(hid, key=str(path))
            flash(f"새 키 {path.name}을 만들어 이 대상에 연결했습니다. 이제 ‘서버에 키 설치’로 공개 키를 서버에 넣으세요.", "ok")
            return redirect(url_for("host", hid=hid) + "#auth")
        flash(f"새 키 {path.name}을 만들었습니다.", "ok")
        return redirect(url_for("index"))

    @app.post("/hosts/<int:hid>/edit")
    def edit_host(hid):
        h = host_or_404(hid)
        try:
            if "jump_id" in request.form:
                return edit_jump(h)
            if "host" in request.form:
                return edit_info(h)
            fields = {"name": ssh.check_name(request.form.get("name", h["name"])),
                      "key": ssh.check_key(request.form.get("key"), home),
                      "note": (request.form.get("note", h["note"]) or "").strip()[:200]}
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid) + "#auth")
        store.update_host(hid, **fields)
        store.log("대상 수정", fields["name"], "", "ok", detail=f"키 {Path(fields['key']).name if fields['key'] else '없음'}")
        flash("대상 정보를 저장했습니다.", "ok")
        return redirect(url_for("host", hid=hid) + "#auth")

    def edit_info(h):
        """Name, address, group and note. A new address is a new server: its
        host key has to be confirmed again."""
        f = request.form
        fields = {"name": ssh.check_name(f.get("name")), "host": ssh.check_host(f.get("host")), "port": ssh.check_port(f.get("port")),
                  "user": ssh.check_user(f.get("user")), "grp": sessions.group_name(f.get("grp")), "note": (f.get("note") or "").strip()[:200]}
        moved = (fields["host"], fields["port"]) != (h["host"], h["port"])
        if moved or fields["user"] != h["user"]:
            if any(manager.running(t["id"]) for t in store.transfers(h["id"])):
                raise Invalid("전송 중에는 주소를 바꿀 수 없습니다.")
            if store.routed_through(h["id"]):
                raise Invalid("이 대상을 경유하는 대상이 있어 주소를 바꿀 수 없습니다. 먼저 그 대상들의 경로를 바꾸세요.")
        old = target(h)
        store.update_host(h["id"], **fields)
        if moved:
            ssh.forget(known, old)
        store.log("대상 수정", fields["name"], "", "ok", detail=f"{old.route} → {target(store.host(h['id'])).route}")
        flash("대상 정보를 저장했습니다." + (" 주소가 바뀌어 호스트 키를 다시 확인해야 합니다." if moved else ""), "ok")
        return redirect(url_for("host", hid=h["id"]) + ("#hostkey" if moved else "#info"))

    def edit_jump(h):
        jid = jump_field(request.form.get("jump_id"), h["id"])
        if jid == h["jump_id"]:
            return redirect(url_for("host", hid=h["id"]) + "#route")
        if any(manager.running(t["id"]) for t in store.transfers(h["id"])):
            raise Invalid("전송 중에는 경로를 바꿀 수 없습니다.")
        old = target(h)
        store.update_host(h["id"], jump_id=jid)
        # The route is part of the host key entry: the old one no longer applies.
        ssh.forget(known, old)
        new = target(store.host(h["id"]))
        store.log("경유 변경", h["name"], "", "ok", detail=f"{old.route} → {new.route}")
        flash("접속 경로를 바꿨습니다. 새 경로로 호스트 키를 다시 확인하세요.", "ok")
        return redirect(url_for("host", hid=h["id"]) + "#hostkey")

    @app.route("/hosts/new", methods=["GET", "POST"])
    def new_host():
        form = request.form
        if request.method == "POST":
            try:
                fields = {"name": ssh.check_name(form.get("name")), "host": ssh.check_host(form.get("host")),
                          "port": ssh.check_port(form.get("port", "22")), "user": ssh.check_user(form.get("user")),
                          "key": ssh.check_key(form.get("key"), Path(app.config["HOME"])),
                          "note": (form.get("note") or "").strip()[:200], "jump_id": jump_field(form.get("jump_id")),
                          "grp": sessions.group_name(form.get("grp"))}
                hid = store.add_host(**fields)
                store.log("대상 등록", fields["name"], "", "ok", detail=target(store.host(hid)).route)
                flash("대상을 등록했습니다. 다음 단계는 호스트 키 확인입니다.", "ok")
                return redirect(url_for("host", hid=hid))
            except Invalid as e:
                flash(str(e), "error")
        src = store.host(request.args.get("copy", 0, type=int)) if request.method == "GET" else None
        if src:     # duplicate: the same settings, to be changed before saving
            form = {**{k: src[k] or "" for k in ("host", "user", "key", "note", "grp", "jump_id")},
                    "port": str(src["port"]), "name": f"{src['name'][:34]} 복사본"}
        return render_template("new_host.html", form=form, copy=src, keys=remote.keys(home), config=len(remote.import_config(home)),
                               jumps=store.jump_choices(), groups=store.groups())

    @app.get("/hosts/<int:hid>")
    def host(hid):
        h = host_or_404(hid)
        t = target(h)
        scan = pending.get(session.get(f"scan-{hid}", ""))
        pub = (h["key"] + ".pub") if h["key"] and Path(h["key"] + ".pub").exists() else None
        return render_template(
            "host.html", h=h, t=t, keys=ssh.known(known, t), checks=store.checks(hid),
            transfers=store.transfers(hid, 10), scan=scan, my_keys=remote.keys(home), pub=pub,
            copy_cmd=ssh.display(remote.copy_id_argv(t, known, pub or "~/.ssh/KEY.pub")),
            terminal=ssh.display(ssh.ssh_argv(t, known, batch=False)),
            check_cmd=ssh.display(ssh.ssh_argv(t, known, ["true"])),
            can_open=bool(app.config["TERMINAL"] and terminal_program()),
            downloads=str(manager.downloads()), jump=store.host(h["jump_id"]) if h["jump_id"] else None, groups=store.groups(),
            jumps=store.jump_choices(exclude=hid), routed=store.routed_through(hid), unready=jump_unready(h))

    @app.post("/hosts/<int:hid>/scan")
    def scan(hid):
        h = host_or_404(hid)
        if not start_scan(hid, h):
            return redirect(url_for("host", hid=hid))
        return redirect(url_for("host", hid=hid) + "#hostkey")

    @app.post("/hosts/<int:hid>/trust")
    def trust(hid):
        h = host_or_404(hid)
        token = session.pop(f"scan-{hid}", "")
        scan = pending.pop(token, None)
        if not scan or scan.get("hid") != hid or request.form.get("confirm") != "yes":
            flash("지문 확인란을 선택한 뒤 등록하세요. 조회 결과가 만료되었다면 다시 조회합니다.", "error")
            return redirect(url_for("host", hid=hid))
        try:
            ssh.trust(known, target(h), scan["lines"])
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid))
        store.log("호스트 키 등록", h["name"], f"known_hosts ← {len(scan['lines'])}개 키", "ok",
                  detail=", ".join(f"{k} {p}" for k, p in scan["prints"]))
        flash("호스트 키를 등록했습니다. 이제 접속 점검을 실행하세요.", "ok")
        return redirect(url_for("host", hid=hid))

    @app.post("/hosts/<int:hid>/forget")
    def forget(hid):
        h = host_or_404(hid)
        ssh.forget(known, target(h))
        store.log("호스트 키 삭제", h["name"], f"known_hosts ✕ {target(h).known_name}", "ok")
        flash("등록된 호스트 키를 지웠습니다.", "ok")
        return redirect(url_for("host", hid=hid))

    @app.post("/hosts/<int:hid>/check")
    def check(hid):
        h = host_or_404(hid)
        reason = jump_unready(h)
        if reason:
            flash(reason, "error")
            return redirect(url_for("host", hid=hid))
        res = ssh.check(target(h), known)
        outcome = res.outcome
        store.add_check(hid, outcome, res.seconds, res.stderr)
        store.log("접속 점검", h["name"], ssh.display(res.argv), outcome, res.seconds, res.stderr)
        flash(f"{ssh.OUTCOMES[outcome][0]} · {res.seconds:.2f}초 — {ssh.OUTCOMES[outcome][1]}", "ok" if outcome == "ok" else "error")
        return redirect(url_for("host", hid=hid))

    def delete_host(h):
        if any(manager.running(t["id"]) for t in store.transfers(h["id"])):
            raise Invalid("전송 중에는 삭제할 수 없습니다.")
        users = store.routed_through(h["id"])
        if users:
            raise Invalid("이 대상을 경유하는 대상이 있어 삭제할 수 없습니다: " + ", ".join(u["name"] for u in users[:3]))
        ssh.forget(known, target(h))
        store.delete_host(h["id"])
        store.log("대상 삭제", h["name"], "", "ok")

    @app.post("/hosts/<int:hid>/delete")
    def delete(hid):
        h = host_or_404(hid)
        try:
            delete_host(h)
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid))
        flash("대상과 호스트 키를 삭제했습니다.", "ok")
        return redirect(url_for("index"))

    @app.post("/hosts/<int:hid>/terminal")
    def terminal(hid):
        h = host_or_404(hid)
        program = terminal_program()
        if not (app.config["TERMINAL"] and program):
            flash("이 환경에서는 터미널 창을 열 수 없습니다. 표시된 명령을 터미널에 붙여 넣거나 TUI(./run.sh tui)를 사용하세요.", "error")
            return redirect(url_for("host", hid=hid))
        argv = ssh.ssh_argv(target(h), known, batch=False)
        launch = [program, "--", *argv] if program.endswith("gnome-terminal") else [program, "-e", *argv]
        subprocess.Popen(launch, env=os.environ.copy(), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        store.log("터미널 열기", h["name"], ssh.display(argv), "launched")
        flash("새 터미널 창에서 접속을 시작했습니다.", "ok")
        return redirect(url_for("host", hid=hid))

    # -- browser terminal ---------------------------------------------------
    def session_exit(h, about):
        def done(s):
            outcome = s.outcome or "error"
            if about:
                about["noted"].wait(10)      # its start is recorded first
                link.closed(about["id"], s.seconds, outcome)
            store.log("터미널 종료" if s.label.startswith("셸") else "키 설치 종료", h["name"], ssh.display(s.argv),
                      outcome, s.seconds, f"종료 코드 {s.code}")
        return done

    def open_shell(h, mode, cols, rows, work=None):
        """A pty running ssh (or ssh-copy-id) for this browser login."""
        t = target(h)
        reason = jump_unready(h)
        if reason or not ssh.known(known, t):
            raise api.NeedsHost(reason or "호스트 키를 먼저 확인하고 등록하세요.")
        if mode == "copy-id":
            pub = (h["key"] + ".pub") if h["key"] else None
            if not pub or not Path(pub).exists():
                raise Invalid("이 대상에 연결된 키가 없습니다. 키를 고르거나 새로 만드세요.")
            # ssh-copy-id keeps its scratch files in ~/.ssh: make sure it exists.
            remote.ssh_dir(home).mkdir(mode=0o700, exist_ok=True)
            argv, label = remote.copy_id_argv(t, known, pub), "키 설치 · " + h["name"]
        else:
            argv, label = ssh.ssh_argv(t, known, batch=False, tty=True), "셸 · " + h["name"]
        about = {"id": "", "noted": threading.Event()} if work else None
        s = terms.open(argv, owner(), label, cols, rows, on_exit=session_exit(h, about), env={"HOME": str(home)}, hid=h["id"])
        if work:
            s.work = work["id"]
            try:
                about["id"] = link.opened(work, h["name"])
            finally:
                about["noted"].set()
        store.touch_host(h["id"])
        store.log("터미널 시작" if mode != "copy-id" else "키 설치 시작", h["name"], ssh.display(argv), "started")
        return s

    @app.post("/hosts/<int:hid>/shell")
    def shell(hid):
        h = host_or_404(hid)
        try:
            s = open_shell(h, request.form.get("mode", "shell"), request.form.get("cols", 110, type=int), request.form.get("rows", 32, type=int))
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid) + ("#hostkey" if isinstance(e, api.NeedsHost) else "#auth"))
        return redirect(url_for("work", open=s.id))

    # -- tickets from PIOC -----------------------------------------------------
    @app.get("/pioc/<code>")
    def from_pioc(code):
        """The button on a PIOC ticket leads here with a one-time code."""
        try:
            w = link.redeem(code)
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("work"))
        store.log("PIOC 요청 열기", f"#{w['ticket']:04d}", "", "ok", detail=w["title"])
        return redirect(url_for("work", ticket=w["id"]) if w["hid"] else url_for("ticket_server", wid=w["id"]))

    @app.route("/works/<wid>", methods=["GET", "POST"])
    def ticket_server(wid):
        w = link.work(wid) or abort(404)
        if request.method == "POST":
            h = store.host(request.form.get("hid", 0, type=int))
            if h:
                link.choose(w, h)
                store.log("PIOC 요청 서버 선택", f"#{w['ticket']:04d}", "", "ok", detail=h["name"])
                return redirect(url_for("work", ticket=wid))
            flash("접속할 서버를 고르세요.", "error")
        return render_template("ticket.html", w=w, hosts=ctx.host_list(), picked=link.guess(w))

    @app.route("/link", methods=["GET", "POST"])
    def pioc_link():
        if request.method == "POST":
            off = request.form.get("action") == "disconnect"
            try:
                if off:
                    link.disconnect()
                else:
                    link.connect(request.form.get("port", ""), request.form.get("key", ""))
            except Invalid as e:
                flash(str(e), "error")
            else:
                store.log("PIOC 연결 해제" if off else "PIOC 연결", "PIOC", "", "ok")
                flash("PIOC 연결을 해제했습니다." if off else "PIOC와 연결했습니다.", "ok")
            return redirect(url_for("pioc_link"))
        return render_template("link.html", v=link.view())

    @app.get("/work")
    def work():
        return render_template("work.html", state=ctx.workspace_state())

    def term_or_404(sid):
        s = terms.get(sid, owner())
        if not s:
            abort(404)
        return s

    @app.get("/term/<sid>")
    def term_page(sid):
        return redirect(url_for("work", open=term_or_404(sid).id))

    @app.post("/term/<sid>/write")
    def term_write(sid):
        s = term_or_404(sid)
        body = request.get_json(silent=True) or {}
        try:
            data = base64.b64decode(body.get("data", ""), validate=True)
        except ValueError:
            abort(400)
        if isinstance(body.get("cols"), int) and isinstance(body.get("rows"), int):
            s.resize(body["cols"], body["rows"])
        if data:
            s.write(data)
        return jsonify(ok=True)

    @app.post("/term/<sid>/close")
    def term_close(sid):
        s = term_or_404(sid)
        s.close()
        return jsonify(ok=True)

    # -- remote files (SFTP browser) ------------------------------------------
    @app.get("/hosts/<int:hid>/files")
    def files(hid):
        h = host_or_404(hid)
        t = target(h)
        return render_template("files.html", h=h, path=request.args.get("path", ""), route=f"{t.jump.label} 경유" if t.jump else None)

    @app.get("/transfers/<int:tid>/file")
    def transfer_file(tid):
        row = store.transfer(tid) or abort(404)
        path = Path(row["local"]).resolve()
        if row["direction"] != "download" or row["state"] != "verified" or manager.downloads().resolve() not in path.parents:
            abort(404)
        if row["kind"] != "folder":
            return send_file(path, as_attachment=True, download_name=Path(row["remote"]).name)
        # A verified folder goes to the browser as one zip built on demand.
        out = tempfile.TemporaryFile()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(p for p in path.rglob("*") if p.is_file() and not p.is_symlink()):
                z.write(f, Path(path.name.split("-", 1)[-1]) / f.relative_to(path))
        out.seek(0)
        return send_file(out, as_attachment=True, download_name=Path(row["remote"]).name + ".zip",
                         mimetype="application/zip")

    # -- transfers ----------------------------------------------------------
    @app.post("/hosts/<int:hid>/transfers")
    def new_transfer(hid):
        h = host_or_404(hid)
        f = request.form
        try:
            tid = manager.create(h, f.get("direction"), f.get("local", ""), f.get("remote", ""),
                                 "overwrite" if f.get("overwrite") == "yes" else "ask")
            manager.start(tid)
        except Invalid as e:
            flash(str(e), "error")
            return redirect(url_for("host", hid=hid) + "#transfer")
        return redirect(url_for("transfer", tid=tid))

    @app.get("/transfers")
    def transfers():
        return render_template("transfers.html", rows=store.transfers(limit=100), running=manager.running)

    @app.get("/transfers/<int:tid>")
    def transfer(tid):
        row = store.transfer(tid) or abort(404)
        return render_template("transfer.html", t=row, running=manager.running(tid))

    @app.get("/transfers/<int:tid>/status")
    def transfer_status(tid):
        row = store.transfer(tid) or abort(404)
        done = manager.progress(row) if row["state"] == "running" else row["done"]
        speed, left = manager.rate(tid, row["size"], done) if row["state"] == "running" else (None, None)
        return jsonify(state=row["state"], label=STATES[row["state"]], done=done, size=row["size"],
                       message=row["message"], running=manager.running(tid), speed=speed, left=left)

    @app.post("/transfers/<int:tid>/<action>")
    def transfer_action(tid, action):
        store.transfer(tid) or abort(404)
        try:
            if action == "cancel":
                manager.cancel(tid)
                flash("전송을 중단했습니다. 받은 부분은 남아 있어 이어 보낼 수 있습니다.", "ok")
            elif action == "resume":
                manager.start(tid, resume=True)
            elif action == "verify":
                state = manager.verify(tid)
                flash(STATES[state], "ok" if state == "verified" else "error")
            else:
                abort(404)
        except Invalid as e:
            flash(str(e), "error")
        return redirect(url_for("transfer", tid=tid))

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            f = request.form
            try:
                prefs.save(store, {**{k: f.get(k) for k in (*prefs.CHOICES, *prefs.RANGES)},
                                   **{k: f.get(k) == "yes" for k, v in prefs.DEFAULTS.items() if isinstance(v, bool)}})
                flash("설정을 저장했습니다. 열려 있는 작업 공간은 새로 고치면 바뀝니다.", "ok")
            except Invalid as e:
                flash(str(e), "error")
            return redirect(url_for("settings"))
        return render_template("settings.html", p=prefs.load(store), choices=prefs.CHOICES, ranges=prefs.RANGES)

    @app.get("/audit")
    def audit():
        return render_template("audit.html", rows=store.audit(200))

    ctx = SimpleNamespace(link=link, store=store, known=known, manager=manager, terms=terms, home=home, data=data, owner=owner, target=target,
                          jump_unready=jump_unready, host_or_404=host_or_404, start_scan=start_scan, quick_add=quick_add,
                          open_shell=open_shell, delete_host=delete_host)
    api.register(app, ctx)
    return app


def terminal_program() -> str | None:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return None
    for name in ("gnome-terminal", "x-terminal-emulator"):
        path = shutil.which(name)
        if path:
            return path
    return None
