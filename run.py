"""Start TAC on loopback and print the private launch address.

Usage: python run.py [--port 8780]   ·   python run.py tui
"""
import argparse
import os
import secrets
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", nargs="?", default="web", choices=["web", "tui"])
    parser.add_argument("--port", type=int, default=int(os.environ.get("TAC_PORT", "8780")))
    args = parser.parse_args()
    if args.mode == "tui":
        from tac.tui.app import main as tui
        return tui()
    from werkzeug.serving import run_simple
    from tac.web.app import create_app
    token = secrets.token_urlsafe(24)
    app = create_app({"LAUNCH_TOKEN": token})
    print(f"TAC 준비 완료 · 이 주소는 공유하지 마세요\n  http://127.0.0.1:{args.port}/enter/{token}", flush=True)
    run_simple("127.0.0.1", args.port, app, threaded=True, use_reloader=False)


if __name__ == "__main__":
    sys.exit(main())
