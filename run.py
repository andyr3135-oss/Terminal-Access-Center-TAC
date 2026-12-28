"""Start TAC on loopback and open it in the browser.

Usage: ./run.sh [--port 8780] [--no-browser]  ·  ./run.sh tui  ·  ./run.sh install
"""
import argparse
import os
import secrets
import socket
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent


def free_port(start: int) -> int:
    """First free loopback port from `start` (tries 20)."""
    for port in range(start, start + 20):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"127.0.0.1:{start}~{start + 19} 포트가 모두 사용 중입니다. --port 로 다른 포트를 지정하세요.")


def install() -> int:
    """Add a TAC entry to the desktop application menu."""
    apps = Path.home() / ".local/share/applications"
    apps.mkdir(parents=True, exist_ok=True)
    entry = apps / "tac.desktop"
    entry.write_text("[Desktop Entry]\nType=Application\nName=PTAC · Terminal Access Center\n"
                     "Comment=SSH 원격 접속과 SFTP 파일 전송\n"
                     f"Exec={HERE / 'run.sh'}\nIcon=utilities-terminal\nTerminal=true\nCategories=Network;RemoteAccess;\n")
    print(f"프로그램 메뉴에 ‘PTAC’를 추가했습니다: {entry}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="PTAC · SSH 원격 접속과 SFTP 전송")
    parser.add_argument("mode", nargs="?", default="web", choices=["web", "tui", "install"])
    parser.add_argument("--port", type=int, default=int(os.environ.get("TAC_PORT", "8780")))
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않습니다")
    args = parser.parse_args()
    if args.mode == "tui":
        from tac.tui.app import main as tui
        return tui()
    if args.mode == "install":
        return install()
    from werkzeug.serving import make_server
    from tac.web.app import create_app
    token = secrets.token_urlsafe(24)
    app = create_app({"LAUNCH_TOKEN": token})
    port = free_port(args.port)
    server = make_server("127.0.0.1", port, app, threaded=True)
    url = f"http://127.0.0.1:{port}/enter/{token}"
    app.extensions["tac"]["link"].start(port)
    print("PTAC 준비 완료 · 종료하려면 Ctrl+C", flush=True)
    print(f"  {url}\n  (이 주소는 이 PC 전용 입장권입니다. 다른 사람과 공유하지 마세요.)", flush=True)
    if not args.no_browser and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        threading.Timer(0.6, lambda: webbrowser.open(url, new=2)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nTAC를 종료합니다. 열려 있던 원격 터미널도 닫습니다.")
    finally:
        app.extensions["tac"]["terms"].close_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
