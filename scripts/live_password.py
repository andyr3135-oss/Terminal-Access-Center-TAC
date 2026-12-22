"""Live check on the isolated lab VM: password-only account → browser terminal
login → new key → install key (ssh-copy-id) → key check → file browser.

Prepare a throwaway account on the VM with PasswordAuthentication allowed only
for it, write its password to a 600 file outside the repository, then:
python -m scripts.live_password /path/to/password-file
The password is read from that file and never printed or stored.
"""
import base64, re, sys, tempfile, time
from pathlib import Path
from tac.web.app import create_app
pw = Path(sys.argv[1]).read_text().strip()
root = Path(tempfile.mkdtemp(prefix="tac-pw-", dir=Path.home()/".cache")); home = root/"home"; home.mkdir()
app = create_app({"DATA_DIR": root/"data", "HOME": home, "LAUNCH_TOKEN": "t", "TERMINAL": False})
c = app.test_client(); c.get("/enter/t")
with c.session_transaction() as s: csrf = s["csrf"]
H = {"X-CSRF": csrf}
c.post("/connect", data={"csrf": csrf, "address": "ssh -p 25438 tacpw@127.0.0.1"})
c.post("/hosts/1/trust", data={"csrf": csrf, "confirm": "yes"})
c.post("/hosts/1/check", data={"csrf": csrf})
st = app.extensions["tac"]["store"]
print("check before key:", st.checks(1)[0]["outcome"])
def session(mode, steps):
    r = c.post("/hosts/1/shell", data={"csrf": csrf, "mode": mode}); sid = r.location.split("/term/")[1].split("?")[0]
    pos, out = 0, b""
    for want, send in steps:
        for _ in range(12):
            j = c.get(f"/term/{sid}/read?pos={pos}&wait=6").get_json(); out += base64.b64decode(j["data"]); pos = j["pos"]
            if re.search(want, out.decode(errors="replace")) or j["closed"]: break
        if send is not None:
            c.post(f"/term/{sid}/write", json={"data": base64.b64encode(send.encode()).decode()}, headers=H)
    for _ in range(12):
        j = c.get(f"/term/{sid}/read?pos={pos}&wait=6").get_json(); out += base64.b64decode(j["data"]); pos = j["pos"]
        if j["closed"]: break
    text = out.decode(errors="replace")
    return j, text
j, text = session("shell", [(r"[Pp]assword:", pw + "\n"), (r"\$ ", "whoami; exit\n")])
print("password shell:", j["outcome"], j["code"], "tacpw" in text.split("whoami")[-1], pw in text)
r = c.post("/keys/new", data={"csrf": csrf, "hid": 1}); print("key", sorted(p.name for p in (home/".ssh").iterdir()), oct((home/".ssh/tac_ed25519").stat().st_mode & 0o777), st.host(1)["key"].endswith("tac_ed25519"))
j, text = session("copy-id", [(r"[Pp]assword:", pw + "\n")])
print("copy-id:", j["outcome"], j["code"], "Number of key(s) added: 1" in text)
c.post("/hosts/1/check", data={"csrf": csrf}); print("check after key:", st.checks(1)[0]["outcome"])
html = c.get("/hosts/1/files").get_data(as_text=True); print("files:", re.findall(r'aria-current="location">([^<]+)', html))
j, text = session("shell", [(r"[Pp]assword:|\$ ", "echo KEYLOGIN-OK; exit\n")])
print("key shell:", j["outcome"], "KEYLOGIN-OK" in text, "assword" in text)
print([a["action"]+":"+a["outcome"] for a in st.audit(30)])
print("password in db:", pw.encode() in (root/"data/tac.sqlite3").read_bytes())
