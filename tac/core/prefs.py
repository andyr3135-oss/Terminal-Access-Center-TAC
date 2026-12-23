"""Workspace settings: one table of names, defaults and allowed values."""
from __future__ import annotations

from .ssh import Invalid

THEMES = {"ptac": "PTAC", "black": "Black", "dracula": "Dracula"}
FONTS = {"auto": "기본 (JetBrains Mono)", "geist": "Geist Mono", "jetbrains": "JetBrains Mono",
         "dejavu": "DejaVu Sans Mono", "ubuntu": "Ubuntu Mono", "noto": "Noto Sans Mono CJK KR", "system": "시스템 고정폭"}
RIGHT = {"menu": "메뉴 열기", "paste": "바로 붙여넣기"}
RESTORE = {"layout": "배치만 되살리고 Enter로 접속", "connect": "배치를 되살리고 바로 접속", "off": "빈 화면으로 시작"}
CHOICES = {"theme": THEMES, "font": FONTS, "right": RIGHT, "restore": RESTORE}
RANGES = {"size": (10, 28), "line": (1.0, 1.8), "scrollback": (500, 50000)}
DEFAULTS = {"theme": "ptac", "font": "auto", "size": 14, "line": 1.15, "scrollback": 5000, "blink": True,
            "copy_select": False, "right": "menu", "paste_confirm": True, "restore": "layout"}


def load(store) -> dict:
    saved = store.setting("prefs", {})
    return {k: saved.get(k, v) for k, v in DEFAULTS.items()}


def save(store, form: dict) -> dict:
    """Validate and store the given keys; the others keep their value."""
    prefs = load(store)
    for key, value in form.items():
        if key not in DEFAULTS:
            raise Invalid("알 수 없는 설정입니다.")
        if key in CHOICES:
            if not isinstance(value, str) or value not in CHOICES[key]:
                raise Invalid("목록에 있는 값을 고르세요.")
        elif key in RANGES:
            low, high = RANGES[key]
            try:
                value = round(float(value), 2) if isinstance(low, float) else int(value)
            except (TypeError, ValueError):
                raise Invalid("숫자를 입력하세요.") from None
            if not low <= value <= high:
                raise Invalid(f"{low}부터 {high} 사이로 입력하세요.")
        elif not isinstance(value, bool):
            raise Invalid("켜기나 끄기를 고르세요.")
        prefs[key] = value
    store.set_setting("prefs", prefs)
    return prefs
