"""Live check on the isolated lab VM: a jump host and folder transfers.

The VM is its own jump host: TAC connects to ubuntu@127.0.0.1:25438 (the
forwarded port) and from there, with ssh -W, to 127.0.0.1:22 inside the VM.
Data lives in a temporary directory; only /tmp/tac-folder on the VM is used.

python -m scripts.live_jump_folder
"""
import io, os, shutil, subprocess, tempfile, time, zipfile
from pathlib import Path
from tac.core import ssh
from tac.web.app import create_app

root = Path(tempfile.mkdtemp(prefix="tac-jump-", dir=Path.home()/".cache"))
app = create_app({"DATA_DIR": root/"data", "LAUNCH_TOKEN": "t", "TERMINAL": False, "LIMIT_KBIT": 4000})
c = app.test_client(); c.get("/enter/t")
with c.session_transaction() as s: csrf = s["csrf"]
x = app.extensions["tac"]; store, mgr, known = x["store"], x["manager"], x["known"]
K = str(Path.home()/".local/share/lac-lab/vmkey"); KH = str(Path.home()/".local/share/lac-lab/known_hosts")
lab = ["ssh", "-i", K, "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={KH}", "-p", "25438", "ubuntu@127.0.0.1"]
post = lambda url, **d: c.post(url, data={"csrf": csrf, **d}, follow_redirects=True).get_data(as_text=True)
flash = lambda page: [l.strip() for l in page.split('class="flash')[1:2]]
clock = time.time()

def wait(tid, limit=600):
    t0 = time.time()
    while store.transfer(tid)["state"] in ("running", "verifying", "queued", "ready") and time.time() - t0 < limit:
        time.sleep(1)
    return store.transfer(tid)

# 1. jump host: register, confirm key, check
c.post("/connect", data={"csrf": csrf, "address": "ubuntu@127.0.0.1:25438", "key": K})
post("/hosts/1/trust", confirm="yes")
print("jump check:", flash(post("/hosts/1/check"))[0][:40])

# 2. inner target through the jump: blocked until..., scan via jump, trust, check
r = c.post("/connect", data={"csrf": csrf, "address": "ubuntu@127.0.0.1:22", "key": K, "jump_id": "1"})
inner = store.find_host("127.0.0.1", 22, "ubuntu", 1)
hid = inner["id"]
scan = c.get(f"/hosts/{hid}").get_data(as_text=True)
direct = dict(ssh.known(known, store.target(store.host(1))))
print("inner name:", inner["name"], "| fingerprint shown:", "SHA256:" in scan,
      "| same sshd as jump (ed25519):", direct.get("ssh-ed25519", "?") in scan)
post(f"/hosts/{hid}/trust", confirm="yes")
t = store.target(store.host(hid))
print("known_hosts entry:", t.known_name in known.read_text())
t0 = time.time(); page = post(f"/hosts/{hid}/check")
print("inner check:", flash(page)[0][:30], round(time.time() - t0, 1), "s")

# 3. closed port behind the jump
r = c.post("/connect", data={"csrf": csrf, "address": "ubuntu@127.0.0.1:2299", "key": K, "jump_id": "1"})
page = c.get(r.location.split("#")[0]).get_data(as_text=True)
print("closed port via jump:", "연결 거부" in page)

# 4. browser terminal through the jump
r = c.post(f"/hosts/{hid}/shell", data={"csrf": csrf}); sid = r.location.split("/term/")[1].split("?")[0]
import base64
out, pos = "", 0
for _ in range(40):
    j = c.get(f"/term/{sid}/read?pos={pos}&wait=1").get_json(); pos = j["pos"]
    out += base64.b64decode(j["data"]).decode(errors="replace")
    if "$ " in out: break
c.post(f"/term/{sid}/write", json={"data": base64.b64encode(b"echo JUMP-$((6*7)); exit\n").decode()},
       headers={"X-CSRF": csrf})
for _ in range(40):
    j = c.get(f"/term/{sid}/read?pos={pos}&wait=1").get_json(); pos = j["pos"]
    out += base64.b64decode(j["data"]).decode(errors="replace")
    if j["closed"]: break
print("terminal via jump:", "JUMP-42" in out, j["outcome"])

# 5. folder upload through the jump: interrupt, resume, verify
src = root/"photos"; (src/"2024/여름 휴가").mkdir(parents=True); (src/"빈 폴더").mkdir()
(src/"big.bin").write_bytes(os.urandom(6 << 20))
(src/"2024/여름 휴가/사진 1.jpg").write_bytes(os.urandom(300_000))
for i in range(20): (src/f"2024/note-{i}.txt").write_text(f"note {i}\n" * 50)
(src/"link").symlink_to("/etc/hostname")
subprocess.run(lab + ["rm -rf /tmp/tac-folder && mkdir -p /tmp/tac-folder"], timeout=60)
tid = mgr.create(store.host(hid), "upload", str(src), "/tmp/tac-folder/photos"); mgr.start(tid)
time.sleep(6)
mid = mgr.progress(store.transfer(tid)); mgr.cancel(tid); row = wait(tid)
print("upload cut:", row["state"], "| done", row["done"], "of", row["size"], "| progress seen", mid)
post(f"/transfers/{tid}/resume"); row = wait(tid)
print("upload resumed:", row["state"], "attempts", row["attempts"], "|", row["message"])
print("  plans:", [a["detail"] for a in store.audit(60) if a["action"] == "폴더 전송 계획"][::-1])
listing = subprocess.run(lab + ["cd /tmp/tac-folder/photos && find . | LC_ALL=C sort"], capture_output=True, text=True, timeout=60).stdout
print("remote has empty dir:", "./빈 폴더" in listing, "| link skipped:", "./link" not in listing,
      "| not nested:", "./photos" not in listing)

# 6. tamper one remote file → mismatch → send again in full → verified
subprocess.run(lab + ["echo x >> '/tmp/tac-folder/photos/2024/note-3.txt'"], timeout=60)
post(f"/transfers/{tid}/verify"); row = store.transfer(tid)
print("after tamper:", row["state"], "|", row["message"][:60])
post(f"/transfers/{tid}/resume"); row = wait(tid)
print("sent again:", row["state"], "attempts", row["attempts"])

# 7. folder download through the jump: interrupt, resume, verify, zip
r = post(f"/hosts/{hid}/files/get", cwd="/tmp/tac-folder", name="photos")
did = max(t["id"] for t in store.transfers())
time.sleep(6); mgr.cancel(did); row = wait(did)
print("download cut:", row["state"], "| done", row["done"], "of", row["size"])
post(f"/transfers/{did}/resume"); row = wait(did)
print("download resumed:", row["state"], "attempts", row["attempts"], "|", row["message"])
z = c.get(f"/transfers/{did}/file")
with zipfile.ZipFile(io.BytesIO(z.data)) as zf:
    names = zf.namelist()
    same = zf.read("photos/big.bin") == (src/"big.bin").read_bytes()
print("zip:", z.status_code, len(names), "files | big.bin identical:", same)

subprocess.run(lab + ["rm -rf /tmp/tac-folder"], timeout=60)
shutil.rmtree(root)
print("total", round(time.time() - clock), "s")
