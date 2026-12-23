"""One read of one terminal through the shared poll, for the live scripts."""


def read(client, csrf, sid, pos, wait):
    r = client.post("/term/poll", json={"wants": {sid: pos}, "wait": wait}, headers={"X-CSRF": csrf}).get_json()
    return r["items"].get(sid) or {"data": "", "pos": pos, "closed": sid in r["gone"], "outcome": None, "title": None}
