# -*- coding: utf-8 -*-
"""상단 게시판 메뉴 단일 원천 (2026-12-25).

예전엔 게시판 6개 py 에 메뉴가 각각 복사돼 있어 새 게시판을 넣을 때 하나라도 빠지면 거기서만 이동이 안 됐다.
이제 게시판을 늘릴 땐 BOARDS 에 한 줄만 넣는다.
    from board_nav import nav_items ;  nav_items("kr_chart.html")   -> <a> 묶음 (넘긴 파일이 active)
    python board_nav.py --patch     이미 만들어져 있는 html 의 메뉴만 새 목록으로 바꾼다(다시 생성하지 않고)
    python board_nav.py --check     모든 게시판 메뉴가 같은지 검사 (다르면 종료코드 1)
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
BOARDS = [
    ("main_hub.html", "상황판"),
    ("order.html", "주문"),
    ("summary.html", "요약"),
    ("danta_chart.html", "단타"),
    ("kr_chart.html", "차트"),
    ("tr_chart.html", "TR차트"),
    ("binance_chart.html", "바이낸차트"),
    ("us_summary.html", "미국요약"),
]
# 폰(767px 이하)에서만: 8개가 한 줄에 다 들어오게 좁힌다. PC 는 각 게시판 CSS 그대로.
_MOBILE = ('<style>@media (max-width:767px){.top-nav{width:100%;flex-wrap:nowrap}'
           '.top-nav .nav-item{flex:1 1 auto;padding:8px 0;text-align:center;white-space:nowrap;font-size:12px}}</style>')
_RUN = re.compile(r'(?:<style>@media \(max-width:767px\)\{\.top-nav\{[^<]*</style>\s*)?'
                  r'(?:<a href="[^"]+" class="nav-item(?: active)?">[^<]*</a>\s*){3,}')


def nav_items(active: str) -> str:
    return _MOBILE + "\n" + "\n".join(
        f'<a href="{f}" class="nav-item{" active" if f == active else ""}">{t}</a>' for f, t in BOARDS)


def _files():
    return [BASE / f for f, _ in BOARDS]


def patch() -> int:
    bad = 0
    for p in _files():
        if not p.exists():
            print(f"  [없음] {p.name}"); bad = 1; continue
        raw = p.read_bytes().decode("utf-8")
        new, n = _RUN.subn(lambda m: nav_items(p.name) + "\n", raw, count=1)
        if n != 1:
            print(f"  [메뉴 못 찾음] {p.name}"); bad = 1; continue
        if new != raw:
            p.write_bytes(new.encode("utf-8"))
        print(f"  [{'교체' if new != raw else '그대로'}] {p.name}")
    return bad


def check() -> int:
    want, bad = [(f, t) for f, t in BOARDS], 0
    for p in _files():
        s = p.read_text(encoding="utf-8") if p.exists() else ""
        got = re.findall(r'<a href="([^"]+)" class="nav-item(?: active)?">([^<]*)</a>', s)
        act = re.findall(r'<a href="([^"]+)" class="nav-item active">', s)
        ok = got == want and act == [p.name]
        bad |= not ok
        print(f"  [{'OK' if ok else '틀림'}] {p.name} 메뉴 {len(got)}개, 현재표시 {act}")
    return int(bad)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(patch() if "--patch" in sys.argv else check())
