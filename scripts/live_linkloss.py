"""Live check on the isolated lab VM: cut the SSH link during an upload and a
browser terminal, then resume. Needs passwordless sudo on the VM; a timer on
the VM restores the firewall rule by itself after 45 s.

python -m scripts.live_linkloss
"""
import os, subprocess, sys, tempfile, time
from pathlib import Path
from tac.web.app import create_app
root = Path(tempfile.mkdtemp(prefix="tac-loss-", dir=Path.home()/".cache"))
app = create_app({"DATA_DIR": root/"data", "LAUNCH_TOKEN": "t", "TERMINAL": False, "LIMIT_KBIT": 4000})
c = app.test_client(); c.get("/enter/t")
with c.session_transaction() as s: csrf = s["csrf"]
K = str(Path.home()/".local/share/lac-lab/vmkey"); KH = str(Path.home()/".local/share/lac-lab/known_hosts")
lab = ["ssh", "-i", K, "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={KH}", "-p", "25438", "ubuntu@127.0.0.1"]
c.post("/connect", data={"csrf": csrf, "address": "ubuntu@127.0.0.1:25438", "key": K})
c.post("/hosts/1/trust", data={"csrf": csrf, "confirm": "yes"})
src = root/"big.bin"; src.write_bytes(os.urandom(40 << 20))
store, mgr = app.extensions["tac"]["store"], app.extensions["tac"]["manager"]
subprocess.run(lab + ["rm -f /home/ubuntu/tac-loss.bin"], timeout=60)
tid = mgr.create(store.host(1), "upload", str(src), "/home/ubuntu/tac-loss.bin", True); mgr.start(tid)
# terminal session during the cut as well
r = c.post("/hosts/1/shell", data={"csrf": csrf}); sid = r.location.split("/term/")[1].split("?")[0]
time.sleep(25)
before = mgr.progress(store.transfer(tid)); print("before cut", before, store.transfer(tid)["state"])
# drop sshd traffic for 45 s; a timer on the VM restores it by itself
cut = ("sudo iptables -I INPUT -p tcp --dport 22 -j DROP && "
       "sudo systemd-run --quiet --on-active=45 --unit=tac-restore /usr/sbin/iptables -D INPUT -p tcp --dport 22 -j DROP && echo CUT")
print(subprocess.run(lab + [cut], capture_output=True, text=True, timeout=60).stdout.strip())
t0 = time.time()
while store.transfer(tid)["state"] == "running" and time.time() - t0 < 90: time.sleep(1)
row = store.transfer(tid); print("after cut", row["state"], round(time.time()-t0,1), "s", row["message"].splitlines()[0], "| done", row["done"])
j = c.get(f"/term/{sid}/read?pos=0&wait=1").get_json()
for _ in range(30):
    if j["closed"]: break
    time.sleep(1); j = c.get(f"/term/{sid}/read?pos={j['pos']}&wait=1").get_json()
print("terminal", j["closed"], j["outcome"], round(time.time()-t0,1))
while time.time() - t0 < 60: time.sleep(2)
for _ in range(20):
    if subprocess.run(lab + ["true"], timeout=40).returncode == 0: break
    time.sleep(3)
print("link back", round(time.time()-t0,1))
c.post(f"/transfers/{tid}/resume", data={"csrf": csrf})
while store.transfer(tid)["state"] in ("running", "verifying", "queued", "ready"): time.sleep(2)
row = store.transfer(tid); print("resumed", row["state"], row["attempts"], row["local_sha"] == row["remote_sha"])
