"""Save a PNG of the TUI with sample profiles (temporary data dir).

python -m scripts.tui_screenshot [docs/screenshots/tui.png]
"""
import asyncio
import re
import sys
import tempfile
from pathlib import Path

from tac.core.store import Store
from tac.tui.app import TacApp


async def capture(data: Path) -> str:
    st = Store(data / "tac.sqlite3")
    a = st.add_host(name="시험 VM", host="127.0.0.1", port=25438, user="ubuntu", key=None)
    st.add_check(a, "ok", 4.0, "")
    b = st.add_host(name="닫힌 포트", host="127.0.0.1", port=25499, user="ubuntu", key=None)
    st.add_check(b, "refused", 0.1, "Connection refused")
    st.add_host(name="사내 점프 서버", host="bastion.example.com", port=22, user="ops", key=None)
    app = TacApp(data)
    async with app.run_test(size=(110, 26)) as pilot:
        await pilot.pause()
        app.query_one("#result").update("[b]성공[/b] · 4.00초\n접속과 인증에 성공했습니다.\n\n$ ssh -F /dev/null -o BatchMode=yes … -p 25438 -l ubuntu -- 127.0.0.1 true")
        await pilot.pause()
        return app.export_screenshot()


def main(out: Path):
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as d:
        svg = asyncio.run(capture(Path(d)))
        # Drop forced glyph widths so wide Hangul is not squeezed, then rasterize.
        path = Path(d) / "tui.svg"
        path.write_text(re.sub(r'\s*textLength="[^"]*"', "", svg))
        with sync_playwright() as pw:
            b = pw.chromium.launch()
            pg = b.new_page(viewport={"width": 1300, "height": 690})
            pg.goto(path.resolve().as_uri())
            pg.locator("svg").screenshot(path=str(out))
            b.close()


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/screenshots/tui.png"))
