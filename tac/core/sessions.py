"""Bring saved sessions in (OpenSSH config, Xshell .xsh) and take them out.
Passwords are never read: an .xsh file holds them only in encrypted form and
the field is not even looked at."""
from __future__ import annotations

import configparser
import posixpath
import re
from pathlib import Path

from . import ssh
from .ssh import Invalid

FILES = 500


def text_of(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def group_name(value: str | None) -> str:
    value = re.sub(r"[\x00-\x1f\x7f]", "", value or "").strip()
    if len(value) > 40:
        raise Invalid("그룹 이름은 40자 이하입니다.")
    return value


def from_xsh(rel: str, raw: bytes) -> dict:
    """One Xshell session. The folder it sits in becomes its group."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p]
    name = re.sub(r"\.xsh$", "", parts[-1], flags=re.I)[:40]
    group = parts[-2][:40] if len(parts) > 2 else ""     # parts[0] is the picked folder itself
    ini = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=(";",), allow_no_value=True)
    try:
        ini.read_string(text_of(raw))
    except configparser.Error:
        raise Invalid("Xshell 세션 파일 형식이 아닙니다.") from None
    get = lambda section, key: (ini.get(section, key, fallback="") or "").strip()
    if (get("CONNECTION", "Protocol") or "SSH").upper() not in ("SSH", "SFTP"):
        raise Invalid("SSH가 아닌 세션입니다.")
    user = get("CONNECTION:AUTHENTICATION", "UserName")
    if not user:
        raise Invalid("사용자 이름이 저장되지 않은 세션입니다. 직접 등록하세요.")
    note = "Xshell 키: " + get("CONNECTION:AUTHENTICATION", "UserKey")[:80] if get("CONNECTION:AUTHENTICATION", "UserKey") else None
    return {"name": ssh.check_name(name), "host": ssh.check_host(get("CONNECTION", "Host")),
            "port": ssh.check_port(get("CONNECTION", "Port") or 22), "user": ssh.check_user(user), "grp": group_name(group),
            "key": None, "key_note": note, "jump": None, "jump_note": None}


def read_files(files: list[tuple[str, bytes]], home: Path) -> tuple[list[dict], list[tuple[str, str]]]:
    """(sessions found, [(file, why it was left out)]) for files picked in the browser."""
    from .remote import parse_config
    found, left = [], []
    if len(files) > FILES:
        raise Invalid(f"한 번에 {FILES}개까지 가져올 수 있습니다.")
    for rel, raw in files:
        name = posixpath.basename(rel.replace("\\", "/"))
        try:
            if name.lower().endswith(".xsh"):
                found.append(from_xsh(rel, raw))
            elif b"\0" in raw or not re.search(r"^\s*host\s", text_of(raw), re.I | re.M):
                left.append((name, "Xshell 세션(.xsh)이나 OpenSSH config가 아닙니다."))
            else:
                items = parse_config(text_of(raw), home)
                found += items
                if not items:
                    left.append((name, "가져올 수 있는 Host가 없습니다."))
        except Invalid as e:
            left.append((name, str(e)))
    return found, left


def to_config(hosts: list[dict], home: Path) -> str:
    """Registered hosts as an OpenSSH config: ssh itself and TAC both read it.
    No passwords and no key contents, only the path of a key."""
    out = ["# PTAC 접속 대상 내보내기. 비밀번호와 키 내용은 들어 있지 않습니다.", ""]
    alias, seen = {}, set()
    for h in hosts:
        base = re.sub(r"[^\w.-]+", "-", h["name"]).strip("-") or f"host-{h['id']}"
        a, n = base, 2
        while a.lower() in seen:
            a, n = f"{base}-{n}", n + 1
        seen.add(a.lower())
        alias[h["id"]] = a
    for h in hosts:
        if h["grp"]:
            out.append(f"# TAC-Group: {h['grp']}")
        out += [f"Host {alias[h['id']]}", f"  HostName {h['host']}", f"  Port {h['port']}", f"  User {h['user']}"]
        if h["key"]:
            key = Path(h["key"])
            shown = f"~/{key.relative_to(home.resolve()).as_posix()}" if home.resolve() in key.parents else str(key)
            out.append(f'  IdentityFile "{shown}"' if " " in shown else f"  IdentityFile {shown}")
        if h["jump_id"] in alias:
            out.append(f"  ProxyJump {alias[h['jump_id']]}")
        out.append("")
    return "\n".join(out)
