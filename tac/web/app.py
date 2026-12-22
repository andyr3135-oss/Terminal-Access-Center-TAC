"""TAC web console: host profiles, host keys, access checks, SFTP, audit.

Loopback only. A one-time launch token printed by run.sh opens a session;
every POST carries a CSRF token. No route runs a shell: actions go through
tac.core with argv lists.
"""
from __future__ import annotations

import hmac
import os
import secrets
import shutil
import subprocess
from pathlib import Path

from flask import Flask, abort, flash, jsonify, redirect, render_template, request, session, url_for

from tac.core import ssh
from tac.core.ssh import Invalid, Target
from tac.core.store import Store
from tac.core.transfer import STATES, Manager

PENDING_LIMIT = 8


def data_dir() -> Path:
    return Path(os.environ.get("TAC_DATA_DIR") or Path.home() / ".local/state/tac")


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    cfg = {"DATA_DIR": data_dir(), "HOME": Path.home(), "LAUNCH_TOKEN": secrets.token_urlsafe(24),
           "TERMINAL": True, "LIMIT_KBIT": int(os.environ.get("TAC_SFTP_LIMIT_KBIT") or 0) or None}
    cfg.update(config or {})
    data = Path(cfg["DATA_DIR"])
    app.config.update(cfg, SECRET_KEY=secrets.token_bytes(32), SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=64 * 1024)
    store = Store(data / "tac.sqlite3")
    known = data / "known_hosts"
    manager = Manager(store, known, Path(cfg["HOME"]), data, cfg["LIMIT_KBIT"])
    app.extensions["tac"] = {"store": store, "known": known, "manager": manager}
    pending: dict[str, dict] = {}

    def target(h) -> Target:
        return Target(h["host"], h["port"], h["user"], h["key"])

    def host_or_404(hid):
        h = store.host(hid)
        if not h:
            abort(404)
        return h

    # -- session & csrf ---------------------------------------------------
    @app.before_request
    def guard():
        if request.endpoint in ("static", "enter"):
            return
        if not session.get("in"):
            return render_template("locked.html"), 401
        if request.method == "POST":
            sent = request.form.get("csrf") or request.headers.get("X-CSRF", "")
            if not hmac.compare_digest(sent, session.get("csrf", "")):
                abort(400)

    @app.after_request
    def headers(res):
        res.headers.update({
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return res

    @app.get("/enter/<token>")
    def enter(token):
        if not hmac.compare_digest(token, app.config["LAUNCH_TOKEN"]):
            abort(403)
        session.clear()
        session.update({"in": True, "csrf": secrets.token_urlsafe(24)})
        return redirect(url_for("index"))

    @app.context_processor
    def common():
        return {"csrf": session.get("csrf", ""), "OUTCOMES": ssh.OUTCOMES, "STATES": STATES,
                "nav": request.endpoint, "display": ssh.display}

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
        return render_template("index.html", hosts=hosts, transfers=transfers, counts=counts, audit=store.audit(6))

    @app.route("/hosts/new", methods=["GET", "POST"])
    def new_host():
        form = request.form
        if request.method == "POST":
            try:
                fields = {"name": ssh.check_name(form.get("name")), "host": ssh.check_host(form.get("host")),
                          "port": ssh.check_port(form.get("port", "22")), "user": ssh.check_user(form.get("user")),
                          "key": ssh.check_key(form.get("key"), Path(app.config["HOME"])),
                          "note": (form.get("note") or "").strip()[:200]}
                hid = store.add_host(**fields)
                store.log("대상 등록", fields["name"], "", "ok", detail=Target(fields["host"], fields["port"], fields["user"]).label)
                flash("대상을 등록했습니다. 다음 단계는 호스트 키 확인입니다.", "ok")
                return redirect(url_for("host", hid=hid))
            except Invalid as e:
                flash(str(e), "error")
        return render_template("new_host.html", form=form)

    @app.get("/hosts/<int:hid>")
    def host(hid):
        h = host_or_404(hid)
        t = target(h)
        scan = pending.get(session.get(f"scan-{hid}", ""))
        return render_template(
            "host.html", h=h, t=t, keys=ssh.known(known, t), checks=store.checks(hid),
            transfers=store.transfers(hid, 10), scan=scan,
            terminal=ssh.display(ssh.ssh_argv(t, known, batch=False)),
            check_cmd=ssh.display(ssh.ssh_argv(t, known, ["true"])),
            can_open=bool(app.config["TERMINAL"] and terminal_program()),
            downloads=str(manager.downloads()))

    @app.post("/hosts/<int:hid>/scan")
    def scan(hid):
        h = host_or_404(hid)
        t = target(h)
        lines, res = ssh.scan(t)
        if not lines:
            # ssh-keyscan is silent about the reason; one ssh attempt classifies it.
            probe = ssh.check(t, known)
            outcome = probe.outcome if probe.outcome not in ("ok", "hostkey_unknown") else "error"
            store.log("호스트 키 조회", h["name"], ssh.display(res.argv), outcome, res.seconds + probe.seconds, probe.stderr)
            title, text = ssh.OUTCOMES[outcome]
            flash(f"호스트 키를 받지 못했습니다 · {title}. {text}", "error")
            return redirect(url_for("host", hid=hid))
        store.log("호스트 키 조회", h["name"], ssh.display(res.argv), "ok", res.seconds, res.stderr)
        token = secrets.token_urlsafe(12)
        while len(pending) >= PENDING_LIMIT:
            pending.pop(next(iter(pending)))
        pending[token] = {"hid": hid, "lines": lines, "prints": ssh.fingerprints(lines), "command": ssh.display(res.argv)}
        session[f"scan-{hid}"] = token
        return redirect(url_for("host", hid=hid) + "#hostkey")

    @app.post("/hosts/<int:hid>/trust")
    def trust(hid):
        h = host_or_404(hid)
        token = session.pop(f"scan-{hid}", "")
        scan = pending.pop(token, None)
        if not scan or scan["hid"] != hid or request.form.get("confirm") != "yes":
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
        res = ssh.check(target(h), known)
        outcome = res.outcome
        store.add_check(hid, outcome, res.seconds, res.stderr)
        store.log("접속 점검", h["name"], ssh.display(res.argv), outcome, res.seconds, res.stderr)
        flash(f"{ssh.OUTCOMES[outcome][0]} · {res.seconds:.2f}초 — {ssh.OUTCOMES[outcome][1]}", "ok" if outcome == "ok" else "error")
        return redirect(url_for("host", hid=hid))

    @app.post("/hosts/<int:hid>/delete")
    def delete(hid):
        h = host_or_404(hid)
        if any(manager.running(t["id"]) for t in store.transfers(hid)):
            flash("전송 중에는 삭제할 수 없습니다.", "error")
            return redirect(url_for("host", hid=hid))
        ssh.forget(known, target(h))
        store.delete_host(hid)
        store.log("대상 삭제", h["name"], "", "ok")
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

    # -- transfers ----------------------------------------------------------
    @app.post("/hosts/<int:hid>/transfers")
    def new_transfer(hid):
        h = host_or_404(hid)
        f = request.form
        try:
            tid = manager.create(h, f.get("direction"), f.get("local", ""), f.get("remote", ""), f.get("overwrite") == "yes")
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
        return jsonify(state=row["state"], label=STATES[row["state"]], done=done, size=row["size"],
                       message=row["message"], running=manager.running(tid))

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

    @app.get("/audit")
    def audit():
        return render_template("audit.html", rows=store.audit(200))

    return app


def terminal_program() -> str | None:
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return None
    for name in ("gnome-terminal", "x-terminal-emulator"):
        path = shutil.which(name)
        if path:
            return path
    return None
