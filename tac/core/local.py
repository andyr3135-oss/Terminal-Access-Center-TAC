"""This PC's side of the two-pane file view. Everything stays inside the
home folder; ~/.ssh and TAC's own data folder are never listed or changed."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from . import ssh
from .ssh import Invalid

LIMIT = 2000
NAME = re.compile(r"[\x00-\x1f\x7f/]")


def closed(home: Path, data: Path) -> list[Path]:
    return [data.resolve(), (home / ".ssh").resolve()]


def folder(home: Path, data: Path, path: str = "") -> Path:
    """An existing folder inside home ('' or '~' = home itself)."""
    base = home.resolve()
    text = (path or "").strip()
    raw = base if text in ("", "~") else base / text[2:] if text.startswith("~/") else Path(text)
    if not raw.is_absolute() or "\0" in text:
        raise Invalid("이 PC의 경로는 / 또는 ~/ 로 시작합니다.")
    try:
        real = raw.resolve(strict=True)
    except OSError:
        raise Invalid("이 PC에서 그 폴더를 찾을 수 없습니다.") from None
    if real != base and base not in real.parents:
        raise Invalid("이 PC에서는 홈 폴더 안만 볼 수 있습니다.")
    if any(real == c or c in real.parents for c in closed(home, data)):
        raise Invalid("키 폴더와 PTAC 데이터 폴더는 열지 않습니다.")
    if not real.is_dir():
        raise Invalid("폴더가 아닙니다.")
    return real


def short(home: Path, path: Path) -> str:
    """~/… for the screen: the account name stays out of it."""
    rel = path.relative_to(home.resolve())
    return "~" if rel == Path(".") else f"~/{rel.as_posix()}"


def listdir(home: Path, data: Path, path: str = "") -> dict:
    from .transfer import UNSAFE
    cwd = folder(home, data, path)
    hidden = closed(home, data)
    items = []
    try:
        with os.scandir(cwd) as scan:
            for e in scan:
                if Path(e.path) in hidden:
                    continue
                try:
                    link = e.is_symlink()
                    info = e.stat()
                    kind = "dir" if e.is_dir() else "file" if e.is_file() else "other"
                except OSError:
                    continue        # a dangling link or a file that just went away
                items.append({"name": e.name.encode(errors="replace").decode(), "kind": kind, "size": info.st_size,
                              "mtime": int(info.st_mtime), "link": link,
                              "ok": kind != "other" and not link and not UNSAFE.search(e.name)})
    except OSError:
        raise Invalid("이 폴더를 읽을 권한이 없습니다.") from None
    items.sort(key=lambda i: (i["kind"] != "dir", i["name"].startswith("."), i["name"].lower()))
    return {"cwd": short(home, cwd), "parent": None if cwd == home.resolve() else short(home, cwd.parent),
            "items": items[:LIMIT], "cut": len(items) > LIMIT}


def child(home: Path, data: Path, cwd: str, name: str) -> Path:
    name = name or ""
    if name in ("", ".", "..") or len(name.encode(errors="replace")) > 255 or NAME.search(name):
        raise Invalid("이름에는 / 와 제어 문자를 쓸 수 없습니다.")
    path = folder(home, data, cwd) / name
    if path in closed(home, data):
        raise Invalid("키 폴더와 PTAC 데이터 폴더는 바꿀 수 없습니다.")
    return path


def mkdir(home: Path, data: Path, cwd: str, name: str) -> None:
    try:
        child(home, data, cwd, name.strip()).mkdir()
    except FileExistsError:
        raise Invalid("같은 이름이 이미 있습니다.") from None
    except OSError as e:
        raise Invalid(f"폴더를 만들지 못했습니다: {e.strerror}") from None


def rename(home: Path, data: Path, cwd: str, name: str, new: str) -> None:
    src, dst = child(home, data, cwd, name), child(home, data, cwd, new.strip())
    if any(src in c.parents for c in closed(home, data)):
        raise Invalid("PTAC 데이터가 들어 있는 폴더라 이름을 바꿀 수 없습니다.")
    if os.path.lexists(dst):
        raise Invalid("같은 이름이 이미 있습니다.")
    try:
        src.rename(dst)
    except OSError as e:
        raise Invalid(f"이름을 바꾸지 못했습니다: {e.strerror}") from None


def trash(home: Path, data: Path, cwd: str, names: list[str]) -> ssh.Result:
    """Files on this PC go to the desktop's trash, never straight away."""
    gio = shutil.which("gio")
    if not gio:
        raise Invalid("이 PC에 휴지통 도구(gio)가 없어 지우지 않았습니다. 파일 관리자에서 지우세요.")
    paths = [child(home, data, cwd, n) for n in names]
    if any(p in c.parents for p in paths for c in closed(home, data)):
        raise Invalid("PTAC 데이터가 들어 있는 폴더는 지울 수 없습니다.")
    res = ssh.run([gio, "trash", "--", *map(str, paths)], timeout=30)
    if res.code != 0:
        raise Invalid("휴지통으로 옮기지 못했습니다: " + (res.stderr.strip().splitlines() or ["gio 오류"])[-1][-200:])
    return res
