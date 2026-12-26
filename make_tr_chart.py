# -*- coding: utf-8 -*-
r"""TR차트 게시판 (2026-12-25) - TR 스크리너 CSV 7개의 신호 종목을 표 + 차트로 보여준다.

    python make_tr_chart.py    ->  tr_chart.html (껍데기) + tr_chart_data/meta.js, KR.js, US.js, UP.js, BN.js

- CSV 는 읽기만 한다. 매매 봇·스크리너·일봉 캐시(cache/*.parquet)는 안 건드린다.
- 일봉: 캐시에 없는 신호 종목이 많아 네이버(한국·미국)·업비트·바이낸스에서 매번 새로 받는다(약 3초).
- 시장별로 파일을 나눈 이유: 안 바뀐 시장은 내용이 똑같아 git 에 새로 안 쌓인다(저장소 용량).
- 첫 화면 = 개수 표. 숫자를 누르거나 목록에서 고르면 표가 접히고 차트가 나온다. TR차트를 다시 누르면 표.
- 부르는 곳: 0order/tr/tr_after_scan.py (스캔이 끝날 때마다). 손으로는 0order/tr/TR차트_갱신.bat
종료코드: 0 정상 / 1 일봉을 거의 못 받아 게시판을 안 바꿈
"""
import csv
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
sys.path[:0] = [str(BASE), str(ROOT)]
import requests                                                                   # noqa: E402
from board_nav import nav_items                                                   # noqa: E402
from chart_popup_v2 import collect_daily                                          # noqa: E402
from make_us_chart_display import add_trend_states, build_html, collect_ohlcv      # noqa: E402

OUT_HTML = BASE / "tr_chart.html"
DATA_DIR = BASE / "tr_chart_data"
KEEP_BARS = 260          # 약 1년
# (시장, 표 열 이름, CSV)
SRC = [("KR", "코스피", "0order/tr/kp.csv"), ("KR", "코스닥150", "0order/tr/kq.csv"),
       ("US", "SP500", "0order/tr/spx_buy.csv"), ("US", "나스닥", "0order/tr/nq_buy.csv"),
       ("US", "러셀2000", "0order/tr/rty_buy.csv"), ("UP", "업비트", "coin/0order/000_upbit_buy.csv"),
       ("BN", "바이낸스", "coin_binan/000_binance_buy.csv")]
# 매수 신호 9 + 참고 신호 4. 해석은 0order/tr/make_tv_import_txt.py SECTION_RULES 와 같다.
SIGS = ["ORD_B", "1a0", "검정B", "보라B", "VCP1", "BASE", "MA돌파", "저2", "vol빵",
        "당일주도주", "2L1G", "주봉볼·매집", "고점X", "기타"]
N_BUY_SIGS = 9
# 기타 = CSV 신호 칸이 전부 0 인 종목. Pine 의 스캔 조건은 거래량 급증(volSpike)이면 통과인데 vol빵 칸은
# 거래대금 500억 이상일 때만 2 를 찍는다 -> 500억 미만 급증 종목은 스캔에는 나오고 신호는 비어 있다.
HIST = DATA_DIR / "hist.json"      # 증감 비교용: CSV 별 날짜별 마지막 스캔 (최근 4일치)
# 추이 그래프: 시장별 거래일마다 [매수신호, 종목수, *SIGS] 개수 + 비교할 지수 종가. 스캔 때마다 한 칸씩 쌓인다(되돌려 만들 수 없음).
TREND = DATA_DIR / "trend.js"
TREND_IX = {"코스피": ("KR", "KOSPI", "코스피"), "코스닥150": ("KR", "229200", "KODEX 코스닥150"), "SP500": ("US", "SPY", "SPY"),
            "나스닥": ("US", "QQQ", "QQQ"), "러셀2000": ("US", "IWM", "IWM"), "업비트": ("UP", "BTCKRW", "비트코인(원)"),
            "바이낸스": ("BN", "BTCUSDT", "비트코인(달러)")}
TREND_DAYS = 250
# 상승 종목 비율 = 200일선 위에 있는 종목 % (SP500·코스피). 2026-12-25 후보 14개 백테스트로 고름(LIME+GREEN 합은 하위권).
# 종목 명단은 고정 파일이다. 지수 편입·편출이 쌓이면 전 종목 CSV 로 다시 만든다.
RATIO_UNI = DATA_DIR / "ratio_universe.json"
KR_CACHE = BASE / "stock_kr_ohlcv_v3.parquet"             # 읽기만 한다
OPEN = {"KR": ("Asia/Seoul", 9, 0), "US": ("America/New_York", 9, 30), "UP": ("UTC", 0, 0), "BN": ("UTC", 0, 0)}


def signals(row):
    def g(prefix):
        v = next((v for k, v in row.items() if k and k.lstrip("\ufeff").startswith(prefix)), "")
        try:
            return int(float(v or 0))
        except ValueError:
            return 0
    a, n, t = g("ORD_A"), g("신호"), g("추")
    s = [g("ORD_B") == 1, a == 1, a == 2, a == 3, n == 1, n == 2, n == 3, n == 4, g("vol빵") == 2,
         t == 4, t in (1, 2), g("주M") in (1, 2), t == 3]
    return [k for k, ok in zip(SIGS, s) if ok] or ["기타"]


def scan_day(at: str) -> str:
    """스캔이 속한 날. 새벽 01:10 스캔은 전날로 친다(코인 마스터 슬롯)."""
    return (datetime.fromisoformat(at) - timedelta(hours=6)).strftime("%Y-%m-%d")


def compare_base(scans, per_src):
    """이번 스캔을 기록하고, 시장별 '전날(이전 날짜) 마지막 스캔' 을 돌려준다. (비교 종목목록, scans[].base 채움)"""
    try:
        hist = json.loads(HIST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        hist = {}
    prev = {}
    for c in scans:
        c["base"] = ""
        if not c["at"]:
            continue
        day, days = scan_day(c["at"]), hist.setdefault(c["name"], {})
        if day not in days or days[day]["at"] <= c["at"]:
            days[day] = {"at": c["at"], "items": {s: [SIGS.index(k) for k in g] for s, g in per_src[c["name"]].items()}}
        older = [d for d in sorted(days) if d < day]
        if older:
            b = days[older[-1]]
            c["base"] = b["at"]
            for s, g in b["items"].items():
                it = prev.setdefault((c["m"], s), {"s": s, "m": c["m"], "src": [], "sig": []})
                it["src"].append(c["name"])
                it["sig"] = sorted(set(it["sig"]) | set(g))
        hist[c["name"]] = {d: days[d] for d in sorted(days)[-4:]}
    HIST.write_text(json.dumps(hist, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return [{**it, "sig": [SIGS[i] for i in it["sig"]]} for it in prev.values()]


def session_day(mk, at, days):
    """스캔에 담긴 마지막 일봉의 날짜. 장 시작 전 스캔은 직전 거래일 것이다."""
    tz, h, m = OPEN[mk]
    t = datetime.fromisoformat(at).astimezone(ZoneInfo(tz))
    d = (t if (t.hour, t.minute) >= (h, m) else t - timedelta(days=1)).strftime("%Y-%m-%d")
    return max((x for x in days if x <= d), default="")


def trend_counts(sig_lists):
    buy = set(SIGS[:N_BUY_SIGS])
    return [sum(1 for g in sig_lists if buy & set(g)), len(sig_lists)] + [sum(k in g for g in sig_lists) for k in SIGS]


def load_trend():
    try:
        return json.loads(TREND.read_text(encoding="utf-8").split("=", 1)[1].rstrip().rstrip(";"))
    except (OSError, ValueError, IndexError):
        return {}


def ratio_closes(name, syms, first):
    """종목별 종가 표(행=날짜). 미국은 야후에서 한 번에, 한국은 일봉 캐시에서."""
    import pandas as pd
    if name == "코스피":
        d = pd.read_parquet(KR_CACHE, columns=["date", "ticker", "close"])
        d = d[d["ticker"].isin(syms) & (d["close"] > 0)]
        return d.pivot_table(index="date", columns="ticker", values="close")
    import yfinance as yf
    return yf.download([s.replace(".", "-") for s in syms], period="30mo" if first else "1y", auto_adjust=True,
                       progress=False, threads=8)["Close"]


def update_ratio(name, t):
    """t["b"] = {거래일: [200일선 위 %, 위 종목수, 전체]}. 실패하면 지난 값을 그대로 둔다."""
    try:
        old, last = t.get("b") or {}, max(t["px"])
        if name == "SP500" and last in old:                # 장이 끝난 뒤 한 번 받았으면 그날은 다시 안 받는다
            end = datetime.fromisoformat(last + "T16:20").replace(tzinfo=ZoneInfo("America/New_York")).timestamp()
            if t.get("bat", 0) >= end or time.time() < end:
                return
        c = ratio_closes(name, json.loads(RATIO_UNI.read_text(encoding="utf-8"))[name], len(old) < 60)
        c.index = [str(x)[:10] for x in c.index]
        fresh = c.notna().sum(axis=1)
        c = c.ffill(limit=10)
        ma = c.rolling(200).mean()
        n, up = ma.notna().sum(axis=1), (c > ma).sum(axis=1)
        new = {d: [round(up[d] / n[d] * 100, 1), int(up[d]), int(n[d])] for d in c.index
               if d in t["px"] and n[d] >= 250 and fresh[d] >= n[d] * 0.6}
        if new:
            t["b"], t["bat"] = {**old, **new}, int(time.time())
    except Exception as e:                                 # 비율을 못 구해도 표·차트는 나와야 한다
        print(f"[주의] {name} 상승 종목 비율 계산 실패 - 지난 값 유지: {type(e).__name__} {e}")


def save_trend(scans, per_src, data):
    """이번 스캔 개수를 그 거래일 칸에 적는다. 지수를 못 받은 시장(회사망 바이낸스 등)은 지난 지수를 그대로 쓴다."""
    tr = load_trend()
    for c in scans:
        mk, sym, label = TREND_IX[c["name"]]
        t = tr.setdefault(c["name"], {"ix": label, "px": {}, "n": {}})
        t["px"].update({r[0]: float(f"{r[4]:.6g}") for r in data.get((mk, sym)) or []})
        t["px"] = {d: t["px"][d] for d in sorted(t["px"])[-TREND_DAYS:]}
        day = session_day(mk, c["at"], t["px"]) if c["at"] else ""
        if day:
            t["n"][day] = trend_counts(list(per_src[c["name"]].values()))
        t["n"] = {d: t["n"][d] for d in sorted(t["n"])[-TREND_DAYS:]}
        if c["name"] in ("SP500", "코스피") and t["px"]:
            update_ratio(c["name"], t)
            rows = data.get((mk, sym)) or []               # 지수 자체의 200일선 (봉이 모자란 날은 지난 값 유지)
            cl = [r[4] for r in rows]
            ma = {**(t.get("ma") or {}), **{rows[i][0]: float(f"{sum(cl[i - 199:i + 1]) / 200:.6g}") for i in range(199, len(cl))}}
            t["ma"] = {d: v for d, v in sorted(ma.items()) if d in t["px"]}
            t["b"] = {d: v for d, v in sorted((t.get("b") or {}).items()) if d in t["px"]}
    text = "window.TRT=" + json.dumps(tr, ensure_ascii=False, separators=(",", ":")) + ";\n"
    write_if_changed(TREND, text)
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:10]


def scan_time(p: Path) -> str:
    """스캔 완료 시각(ISO). 스탬프가 없으면 빈 값 -> 화면에 '시각 없음'(빨강). 파일 mtime 은 git 이 바꾸므로 안 쓴다."""
    try:
        return json.loads(Path(str(p) + ".stamp.json").read_text(encoding="utf-8"))["finalized_at"]
    except (OSError, KeyError, ValueError):
        return ""


def upbit(sym):
    r = requests.get("https://api.upbit.com/v1/candles/days",
                     params={"market": "KRW-" + sym[:-3], "count": 200}, timeout=15)
    r.raise_for_status()
    time.sleep(0.12)                        # 초당 10회 제한
    return [[x["candle_date_time_kst"][:10], x["opening_price"], x["high_price"], x["low_price"],
             x["trade_price"], x["candle_acc_trade_volume"]] for x in reversed(r.json())]


def binance(sym):
    s = sym.replace(".P", "")
    for url in ("https://api.binance.com/api/v3/klines", "https://fapi.binance.com/fapi/v1/klines"):  # 현물, 없으면 선물
        try:
            rows = requests.get(url, params={"symbol": s, "interval": "1d", "limit": 500}, timeout=15).json()
        except (requests.RequestException, ValueError):
            continue
        if isinstance(rows, list) and rows:
            return [[f"{datetime.fromtimestamp(x[0] / 1000, timezone.utc):%Y-%m-%d}", *map(float, x[1:6])] for x in rows]
    return []


def safe(fn, sym):
    try:
        return fn(sym)
    except Exception as exc:                                          # noqa: BLE001
        print(f"  [일봉ERR] {sym}: {exc}")
        return []


def load_items():
    items, scans, per_src = {}, [], {}
    for mk, name, rel in SRC:
        p, n, blank = ROOT / rel, 0, 0
        per_src[name] = {}
        try:
            with p.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        except OSError as exc:
            print(f"  [경고] {name} CSV 못 읽음: {exc}")
            rows = []
        for r in rows:
            sym = (r.get("심볼") or "").strip()
            if ":" in sym:
                sym = sym.split(":")[-1]
            if not sym:
                continue
            if not (r.get("가격") or "").strip():         # TradingView 가 값 없이 이름만 준 행(바이낸스에 늘 몇 개)
                blank += 1
                continue
            n += 1
            nm = re.sub(r"보통주$", "", (r.get("설명") or "").strip())
            it = items.setdefault((mk, sym), {"s": sym, "n": nm, "m": mk, "src": [], "sig": []})
            it["src"].append(name)
            g = signals(r)
            per_src[name][sym] = g
            it["sig"] = [k for k in SIGS if k in set(it["sig"]) | set(g)]
        scans.append({"name": name, "m": mk, "n": n, "blank": blank, "at": scan_time(p)})
    return items, scans, per_src


def fetch_all(items):
    kr = [s for m, s in items if m == "KR"]
    us = [s for m, s in items if m == "US"]
    data = {("KR", k): v for k, v in (collect_daily(kr) if kr else {}).items()}
    if us:
        got, _ = collect_ohlcv([{"ticker": s, "fetch": s} for s in us])
        for alt in ("", "-", "_"):                        # BRK.B 처럼 점 있는 종목은 표기를 바꿔 다시
            left = [s for s in us if "." in s and not got.get(s)]
            if left:
                g2, _ = collect_ohlcv([{"ticker": s, "fetch": s.replace(".", alt)} for s in left])
                got.update({k: v for k, v in g2.items() if v})
        data.update({("US", k): v for k, v in got.items()})
    for m, s in items:
        if m == "UP":
            data[(m, s)] = safe(upbit, s)
        elif m == "BN":
            data[(m, s)] = safe(binance, s)
    for rows in data.values():                            # 거래정지일은 네이버가 시·고·저를 0 으로 준다 -> 종가
        for r in rows:
            if min(r[1:4]) <= 0 < r[4]:
                r[1:4] = [x if x > 0 else r[4] for x in r[1:4]]
    return data


def pack(rows, days):
    """[날짜,시,고,저,종,거래량,(추세)] -> 작은 정수 배열. 종가는 앞 봉과의 차, 시고저는 종가와의 차."""
    dp = 0
    for r in rows:
        for x in r[1:5]:
            t = f"{x:.8f}".rstrip("0")
            dp = max(dp, len(t.split(".")[1]) if "." in t else 0)
    k, prev, out = 10 ** dp, 0, {"p": dp, "o": [], "h": [], "l": [], "c": [], "v": [], "t": ""}
    for r in rows:
        o, h, l, c = (round(x * k) for x in r[1:5])
        out["o"].append(o - c); out["h"].append(h - c); out["l"].append(l - c); out["c"].append(c - prev)
        out["v"].append(float(f"{r[5]:.4g}") if r[5] < 1000 else int(float(f"{r[5]:.4g}")))
        out["t"] += (r[6][0] if len(r) > 6 else "-")
        prev = c
    idx = [days[r[0]] for r in rows]
    out["d"] = idx[0] if idx == list(range(idx[0], idx[0] + len(idx))) else idx
    return out


def write_if_changed(p: Path, text: str) -> bool:
    b = text.encode("utf-8")
    if p.exists() and p.read_bytes() == b:
        return False
    p.write_bytes(b)
    return True


def main() -> int:
    t0 = time.time()
    items, scans, per_src = load_items()
    data = fetch_all(list(items) + [(mk, sym) for mk, sym, _ in TREND_IX.values() if (mk, sym) not in items])
    index = {(mk, sym): data.get((mk, sym)) for mk, sym, _ in TREND_IX.values()}
    data = {k: v for k, v in data.items() if k in items}
    # 네이버가 통째로 막힌 날 빈 게시판으로 덮지 않는다 (바이낸스는 회사망에서 원래 막힘 -> 제외)
    for m in ("KR", "US", "UP"):
        syms = [k for k in items if k[0] == m]
        ok = sum(1 for k in syms if data.get(k))
        if len(syms) >= 3 and ok < len(syms) * 0.5:
            print(f"[실패] {m} 일봉을 {ok}/{len(syms)}개만 받음 - 게시판을 안 바꿉니다")
            return 1
    states = add_trend_states(data)
    DATA_DIR.mkdir(exist_ok=True)
    ver, changed, total = {}, [], 0
    for m in ("KR", "US", "UP", "BN"):
        rows = {s: (states.get((mk, s)) or [])[-KEEP_BARS:] for mk, s in items if mk == m}
        dates = sorted({r[0] for v in rows.values() for r in v})
        days = {d: i for i, d in enumerate(dates)}
        body = {"days": dates, "sym": {s: pack(v, days) for s, v in sorted(rows.items()) if v}}
        text = f"(window.TRD=window.TRD||{{}}).{m}=" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + ";\n"
        ver[m] = hashlib.md5(text.encode("utf-8")).hexdigest()[:10]
        total += len(text)
        if write_if_changed(DATA_DIR / f"{m}.js", text):
            changed.append(m)
        for (mk, s), it in items.items():
            if mk == m:
                it["last"] = rows[s][-1][0] if rows[s] else ""
    prev = compare_base(scans, per_src)
    meta = {"tv": save_trend(scans, per_src, index), "prev": prev, "made": datetime.now().strftime("%Y-%m-%d %H:%M"), "scans": scans, "ver": ver, "sigs": SIGS,
            "nbuy": N_BUY_SIGS, "items": list(items.values())}
    (DATA_DIR / "meta.js").write_text("window.TRM=" + json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
                                      + ";\n", encoding="utf-8")
    css, core = chart_core()
    if not core:
        print("[실패] make_us_chart_display.py 구조가 바뀌어 그리기 함수를 못 가져옴")
        return 1
    html = TEMPLATE
    for k, v in {"__CSS__": css, "__NAV__": nav_items(OUT_HTML.name), "__CORE__": core}.items():
        html = html.replace(k, v)
    write_if_changed(OUT_HTML, html)
    miss = [it["s"] for it in items.values() if not it["last"]]
    print(f"[OK] TR차트 {len(items)}종목 / 일봉 없음 {len(miss)} {miss[:10]} / 바뀐 시장 {changed or '없음'} / "
          f"{total / 1e6:.2f}MB / {time.time() - t0:.0f}초")
    return 0


def chart_core():
    """4열 차트 화면의 (CSS, JS). TR차트·바이낸차트가 같이 쓴다. 그리기 함수는 차트 게시판 것을 그대로 가져온다. 못 가져오면 ("", "")."""
    old = build_html([], {}, {}, trend_background=True)
    css = old.split("<style>", 1)[1].split("</style>", 1)[0]
    core = old.split("const OHLCV = ", 1)[1].split("function renderAll(){", 1)[0].split("\n", 1)[1]
    core = re.sub(r"^const ORDER = .*\n", "", core, flags=re.M)
    return (css + GRID_CSS, core + GRID_JS) if "function renderCard(" in core else ("", "")


# 1열과 2열 사이만 --mid 만큼 더 벌린다 (마우스를 놓고 스크롤하는 자리). 네 열의 차트 폭은 똑같다.
GRID_CSS = r"""
[hidden]{display:none!important}
.chart-grid{--gap:12px;--mid:12px;--w:calc((100% - 3*var(--gap) - var(--mid))/4)}
.chart-grid>.chart-card:nth-child(4n+2){margin-left:0}
@media(min-width:769px){.chart-grid{grid-template-columns:var(--w) calc(var(--w) + var(--mid)) var(--w) var(--w);gap:var(--gap)}
 .chart-grid>.chart-card.c2{margin-left:var(--mid)}}
.bar{position:sticky;top:0;z-index:20;background:#f0f2f5;padding:8px 0;display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:13px}
.bar select,.bar button{font-size:14px;padding:5px 9px;border:1px solid #cbd5e1;border-radius:6px;background:#fff;cursor:pointer}
#cnt{font-weight:700;color:#334155}
.bdg{font-size:10px;font-weight:700;background:#e0ecff;color:#1d4ed8;border-radius:4px;padding:1px 5px;flex:none}
.chart-title{overflow:hidden}.nm{overflow:hidden;text-overflow:ellipsis;min-width:40px}
.tk{flex:none;font-size:15px;font-weight:800;color:#0f172a}.tk~.nm{min-width:0;font-weight:400;color:#64748b}.chart-title .ms{color:#64748b;flex:none}
.chart-card{content-visibility:auto;contain-intrinsic-size:auto 500px}
.chart-card.zoom{outline:2px solid #3498db}
"""

# 화면에 보이는 차트부터 나눠 그린다. 쓰는 쪽: startGrid() -> newCard(...) 여러 번 -> scrollTo(0,0);tick()
GRID_JS = r"""
const $=id=>document.getElementById(id);
let cards=[],live=new Map(),done=true,MOBILE=false,KEEP=Infinity,queued=false;
const AHEAD=3;                              // 위아래 이만큼의 화면을 미리 그린다
function drop(c){const chs=live.get(c);if(!chs)return;live.delete(c);
  chs.forEach(([ch])=>{const k=ALL_CHARTS.findIndex(x=>x[0]===ch);if(k>=0)ALL_CHARTS.splice(k,1);try{ch.remove();}catch(e){}});
  c.querySelector('.legend').style.display='none';}
function draw(c){
  if(live.has(c)||!c._rows.length)return;
  const k=ALL_CHARTS.length,p=ALL_PRIMS.length;
  renderCard(c.querySelector('.cwrap'),c._rows,c._kr);
  const chs=ALL_CHARTS.slice(k);
  // 휠은 페이지 스크롤이 우선. 차트를 클릭하면 그 차트만 휠 확대, 마우스가 나가면 해제
  chs.forEach(([ch])=>ch.applyOptions({handleScroll:{mouseWheel:false},handleScale:{mouseWheel:false}}));
  ALL_PRIMS.length=p;live.set(c,chs);
}
function clear(){[...live.keys()].forEach(drop);live=new Map();cards=[];$('grid').textContent='';}
function startGrid(){clear();done=false;MOBILE=IS_TOUCH||innerWidth<=768;KEEP=MOBILE?5:Infinity;}   // 폰은 5화면보다 먼 차트를 지워 메모리를 아낀다
// k = 묶음 안에서 몇 번째(0부터, 2열이면 왼쪽을 벌린다), kr = 가격을 정수로, title = 제목 줄 html, last = 마지막 일봉 날짜
function newCard(k,rows,kr,title,last){
  const c=document.createElement('div');c.className='chart-card'+(k%4===1?' c2':'');c._rows=rows;c._kr=kr;
  c.innerHTML='<div class="chart-title">'+title+`<span class="ms" title="마지막 일봉">${last.slice(5)}</span></div>`+
   (rows.length?'<div class="cwrap"><div class="chartbox"><div class="legend"></div><div class="cchart"></div></div><div class="rlab">RSI(14)</div><div class="rchart"></div></div>':'<div class="empty">일봉 없음</div>');
  const zoom=on=>{const chs=live.get(c);if(!chs)return;c.classList.toggle('zoom',on);chs.forEach(([ch])=>ch.applyOptions({handleScale:{mouseWheel:on}}));};
  if(!MOBILE){c.addEventListener('click',()=>zoom(true));c.addEventListener('mouseleave',()=>zoom(false));}
  $('grid').appendChild(c);cards.push(c);return c;
}
const dist=c=>{const r=c.getBoundingClientRect();return r.bottom<0?-r.bottom:r.top>innerHeight?r.top-innerHeight:0;};
function tick(){
  queued=false;if(done&&KEEP===Infinity)return;       // 다 그렸으면 스크롤 때 할 일이 없다
  const ds=cards.map(c=>[dist(c),c]);
  ds.forEach(([d,c])=>{if(d===0)draw(c);});           // 보이는 건 이번 프레임에 바로
  if(KEEP<Infinity)ds.forEach(([d,c])=>{if(d>KEEP*innerHeight)drop(c);});
  const end=performance.now()+10,todo=ds.filter(([d,c])=>!live.has(c)&&c._rows.length&&(KEEP===Infinity||d<=AHEAD*innerHeight)).sort((x,y)=>x[0]-y[0]);
  let k=0;while(k<todo.length&&performance.now()<end)draw(todo[k++][1]);
  if(k<todo.length)want();else done=true;
}
function want(){if(!queued){queued=true;requestAnimationFrame(tick);}}
addEventListener('scroll',want,{passive:true});
let rz;addEventListener('resize',()=>{clearTimeout(rz);rz=setTimeout(()=>{if($('grid').hidden)return;ALL_CHARTS.forEach(([ch,el])=>ch.applyOptions({width:el.clientWidth,height:el.clientHeight}));want();},150);});
"""


TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache"><meta http-equiv="Expires" content="0">
<title>TR차트</title>
<script src="lib/lightweight-charts.standalone.production.js"></script>
<style>__CSS__
.upd{font-size:13px;font-weight:700;color:#334155;margin-bottom:8px}
.old{color:#dc2626!important;font-weight:700}
.tbl{overflow-x:auto;background:#fff;border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.08);max-width:1480px}
.tbl table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
.tbl th,.tbl td{padding:8px 12px;text-align:right;border-bottom:1px solid #eef1f5}
.tbl thead th{background:#f8fafc;color:#475569;font-size:13px;vertical-align:bottom}
.tbl th:first-child,.tbl td:first-child{text-align:left;position:sticky;left:0;background:#fff;font-weight:700}
.tbl thead th:first-child{background:#f8fafc}
.tbl .grp td{background:#f1f5f9;color:#64748b;font-size:12px;font-weight:700;padding:4px 12px}
.tbl .grp td:first-child{background:#f1f5f9}
.tbl .cnt td{font-weight:700;background:#fffbeb}.tbl .cnt td:first-child{background:#fffbeb}
.tbl button{font:inherit;color:#1d4ed8;background:none;border:0;cursor:pointer;padding:2px 6px;border-radius:5px;font-weight:700}
.tbl button:hover{background:#dbeafe}.tbl .z{color:#cbd5e1;padding-right:6px}.tbl .tot{background:#f8fafc}
.tbl .cnt .tot{background:#fffbeb}
.tbl small{display:inline-block;width:30px;padding-left:4px;text-align:left;font-size:11px;font-weight:700}
.tbl td:not(:first-child),.tbl thead th:not(:first-child){padding-left:4px}
.tbl .up,.tbl .up button{color:#16a34a}.tbl .dn,.tbl .dn button,.tbl .dn .z{color:#dc2626}
.tbl th.ds,.tbl tbody td.ds,.tbl thead td.ds{text-align:left;padding-left:20px!important}.tbl td.ds,.tbl .cnt td.ds{font-weight:400;color:#475569}
#tr{font-weight:700;color:#1d4ed8}#tr.on{background:#1d4ed8;border-color:#1d4ed8;color:#fff}
.pop{box-sizing:border-box;max-width:1480px;background:#fff;border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.08);padding:10px 14px}
.pop .chips{display:flex;flex-wrap:wrap;gap:6px}
.pop .chips button{font-size:13px;padding:5px 12px;border:1px solid #cbd5e1;border-radius:999px;background:#fff;color:#334155;cursor:pointer}
.pop .chips button.on{background:#dbeafe;border-color:#60a5fa;color:#1d4ed8;font-weight:700}
.pop svg{display:block;margin-top:6px;touch-action:pan-y}.pop text{font-size:13px;fill:#334155}.pop .m{fill:#94a3b8;font-size:11px}.pop .b{font-weight:700}
.pop .rt{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 12px;margin-top:10px;font-size:14px;color:#475569}.pop .rt b{font-size:34px;line-height:1.1;color:#0f172a}.pop .rt strong{font-size:18px}.pop .rt i{font-style:normal;font-weight:700}
.pop .note{font-size:12px;color:#64748b;margin-top:4px}
.sec{grid-column:1/-1;position:sticky;top:var(--bar,46px);z-index:15;background:#1e3a5f;color:#fff;font-weight:700;font-size:15px;border-radius:6px;padding:8px 12px;margin-top:10px}
.sec span{font-weight:400;font-size:13px;opacity:.85}
.hint{font-size:12px;color:#64748b;margin:8px 2px}
.mk{flex:none;font-size:11px;font-weight:700;line-height:1;color:#fff;border-radius:3px;padding:3px 4px}
.dak{background:#7c3aed}.rus{background:#ea580c}
@media(max-width:768px){.tbl table{font-size:13px}.tbl th,.tbl td{padding:7px 8px}.board{margin-right:-28px}}
@media(max-width:767px){.tbl th.ds,.tbl tbody td.ds,.tbl thead td.ds{padding-left:8px!important;font-size:11px}}
@media screen and (max-width:950px) and (orientation:landscape) and (hover:none) and (pointer:coarse){.top-nav-container,.top-nav{display:none!important}}
</style></head><body>
<div class="top-nav-container"><div class="top-nav">
__NAV__
</div></div>
<h1>📈 TR차트 (TradingView 스캔 신호)</h1>
<div class="upd" id="upd">불러오는 중...</div>
<div class="bar"><button id="back" hidden>◀ 표</button><select id="mk"></select><select id="sg"></select><button id="tr">추이</button><span id="cnt"></span></div>
<div class="board" id="board"><div class="tbl" id="tbl"></div>
<div class="hint">숫자를 누르면 그 종목들의 차트가 나옵니다. <b style="color:#16a34a">녹색 = 늘어남</b>, <b style="color:#dc2626">빨강 = 줄어듦</b> (전날 마지막 스캔과 비교).<br>매수신호와 종목수는 한 종목에 신호가 여러 개 붙어도 한 번만 셉니다. 전체와 미국 합계는 여러 시장에 겹친 종목을 한 번만 셉니다.</div></div>
<div class="chart-grid" id="grid"></div>
<div class="pop" id="pop" hidden></div>
<script>
__CORE__
let M=null,ITEMS=[],BUYS=new Set(),src='';                 // src = 표에서 누른 열(코스피·SP500 등), 목록으로 고르면 풀린다
const MK={ALL:'전체 시장',KR:'한국',US:'미국',UP:'업비트',BN:'바이낸스'};
const OLD_H=26;                             // 하루 한 번은 스캔하므로 26시간 넘으면 지난 데이터
const load=u=>new Promise((ok,no)=>{const s=document.createElement('script');s.src=u;s.onload=ok;s.onerror=()=>no(u);document.head.appendChild(s);});
const isOld=at=>!at||(Date.now()-Date.parse(at))/36e5>OLD_H;
const hm=at=>at?at.slice(5,16).replace('T',' '):'시각 없음';
const hit=(i,mk,s,sg)=>(s?i.src.includes(s):!mk||mk==='ALL'||i.m===mk)&&(!sg||sg==='EACH'||(sg==='BUY'?i.sig.some(s=>BUYS.has(s)):i.sig.includes(sg)));
const count=(mk,s,sg,L=ITEMS)=>L.filter(i=>hit(i,mk,s,sg)).length;

// ── 표 ──  (신호해석 문구는 사용자가 정한 글. 여기만 고치면 된다)
const DESC={
  '매수신호':'아래 매수 신호가 하나라도 있는 종목수',
  '종목수':'스캔 CSV에 실린 전체 종목수',
  'ORD_B':'일봉 상승추세 + 점수 11 이상, 오늘 첫 진입',
  '1a0':'지난주·이번 주 주봉 모두 상승추세 (느린 신호)',
  '검정B':'60일선 돌파 후 10·20일선이 함께 상승 전환',
  '보라B':'5·10·20·60일선이 한곳에 모인 뒤 위로',
  'VCP1':'상승추세에서 흔들림이 줄다가 거래량 싣고 돌파',
  'BASE':'오래된 고점(최대 9개월)을 처음 돌파',
  'MA돌파':'5·10·20일선 아래에서 셋 다 한 번에 돌파',
  '저2':'극심한 과매도에서 탈출 (바닥 반등)',
  'vol빵':'거래량 급증 + 상승 + 거래대금 500억 초과 (한국)',
  '당일주도주':'거래대금 3천억 이상 + 4% 이상 상승 (한국)',
  '2L1G':'일봉 색이 LIME 또는 GREEN (상승추세)',
  '주봉볼·매집':'주봉 거래량 급증 또는 주봉 상승 전환',
  '고점X':'과열 후 식는 중 (추격매수 주의)',
  '기타':'거래량은 급증, 거래대금은 500억 이하 (한국)'};
function table(){
  const cols=[{t:'전체',mk:'ALL',src:'',sub:'중복 제외'}];
  M.scans.forEach((c,k)=>{cols.push({t:c.name,mk:c.m,src:c.name,c});
    if(c.m==='US'&&(M.scans[k+1]||{}).m!=='US')cols.push({t:'미국 합계',mk:'US',src:'',sub:'중복 제외'});});
  // 비교할 지난 스캔이 있는 열만 증감을 단다(합계 열은 그 안의 시장이 모두 있을 때)
  cols.forEach(c=>c.cmp=c.c?!!c.c.base:M.scans.filter(x=>c.mk==='ALL'||x.m===c.mk).every(x=>x.base));
  const cell=(c,sg)=>{const n=count(c.mk,c.src,sg),d=c.cmp?n-count(c.mk,c.src,sg,M.prev):0;
    return `<td class="${c.src?'':'tot'}${d>0?' up':d<0?' dn':''}"${c.cmp?` title="이전 ${n-d} → 지금 ${n}"`:''}>`+(n?`<button data-mk="${c.mk}" data-src="${c.src}" data-sg="${sg}">${n}</button>`:'<span class="z">0</span>')+
      `<small>${d>0?'+'+d:d<0?d:''}</small></td>`;};
  const head='<tr><th>신호</th>'+cols.map(c=>`<th class="${c.src?'':'tot'}${c.c&&isOld(c.c.at)?' old':''}" title="${c.c?'스캔 '+hm(c.c.at)+' / 비교 '+(c.c.base?hm(c.c.base):'없음'):c.sub}">${c.t}</th>`).join('')+'<th class="ds">신호해석</th></tr>';
  const row=(name,sg)=>`<tr${sg===''||sg==='BUY'?' class="cnt"':''}><td>${name}</td>`+cols.map(c=>cell(c,sg)).join('')+`<td class="ds">${DESC[name]||''}</td></tr>`;
  const grp=t=>`<tr class="grp"><td>${t}</td><td colspan="${cols.length+1}"></td></tr>`;
  $('tbl').innerHTML='<table><thead>'+row('매수신호','BUY')+head+'</thead><tbody>'+row('종목수','')+grp('매수 신호')+
    M.sigs.slice(0,M.nbuy).map(s=>row(s,s)).join('')+grp('참고 신호')+M.sigs.slice(M.nbuy).map(s=>row(s,s)).join('')+'</tbody></table>';
  $('tbl').onclick=e=>{const b=e.target.closest('button');if(!b)return;src=b.dataset.src;options(b.dataset.mk,b.dataset.sg);show();};
}
function options(mk,sg){
  $('mk').innerHTML='<option value="">시장 선택</option>'+Object.entries(MK).map(([k,v])=>`<option value="${k}">${v} (${count(k,'','')})</option>`).join('');
  $('sg').innerHTML=`<option value="">신호 선택</option><option value="EACH">전체 신호 - 신호별로 묶어 보기</option><option value="BUY">매수신호 있는 종목 (${count(mk,src,'BUY')})</option>`+M.sigs.map(s=>`<option value="${s}">${s} (${count(mk,src,s)})</option>`).join('');
  $('mk').value=mk;$('sg').value=sg;
}

// ── 추이 ── 추이 버튼을 누르면 표(차트) 자리에 지수 + 모든 신호의 날짜별 종목수가 나오고, 다시 누르면 보던 화면으로 돌아간다
let popM='SP500',popBack=null;
function trend(){
  const t=(window.TRT||{})[popM],P=$('pop');if(!t)return;
  const W=P.clientWidth-28,small=W<600,L=small?74:100,R=small?64:100,all=Object.keys(t.px),days=all.slice(small?-45:-60),n=days.length;
  const names=['매수신호','종목수',...M.sigs],TOP=16,B=t.b&&days.some(d=>t.b[d])?t.b:null,BH=B?(small?90:120):0,room=innerHeight-P.getBoundingClientRect().top-scrollY-134-(B?BH+(small?78:98):0),
    LH=small?24:Math.max(24,Math.min(40,Math.floor(room*.8/names.length))),PH=small?110:Math.max(110,Math.min(240,room-LH*names.length-20)),BY=TOP+PH+34+BH,Y0=B?BY+14:TOP+PH+20,H=Y0+names.length*LH+18;
  const step=(W-L-R)/n,X=i=>L+step*(i+.5),px=days.map(d=>t.px[d]),lo=Math.min(...px),hi=Math.max(...px),ma=days.map(d=>(t.ma||{})[d]),mv=ma.filter(v=>v),y0=Math.min(lo,...mv),y1=Math.max(hi,...mv),Y=v=>TOP+PH-(v-y0)/((y1-y0)||1)*PH;
  const fmt=v=>v>=1000?Math.round(v).toLocaleString():v.toFixed(1),bw=Math.max(2,Math.min(14,step-2)),md=d=>d.slice(5);
  const last=days.reduce((a,d,i)=>t.n[d]?i:a,-1);
  let s=`<text class="b" x="0" y="${TOP+12}">${t.ix.length>8?t.ix.replace(/^KODEX /,''):t.ix}</text>`;
  [hi,lo].forEach(v=>s+=`<line x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#e2e8f0"/><text class="m" x="${W}" y="${Y(v)+4}" text-anchor="end">${v===hi?'최고':'최저'} ${fmt(v)}</text>`);
  s+=`<polyline fill="none" stroke="#2563eb" stroke-width="2" stroke-linejoin="round" points="${px.map((v,i)=>X(i).toFixed(1)+','+Y(v).toFixed(1)).join(' ')}"/>`;
  if(mv.length)s+=`<polyline fill="none" stroke="#ea580c" stroke-width="2" stroke-dasharray="7 3" points="${ma.map((v,i)=>v?X(i).toFixed(1)+','+Y(v).toFixed(1):'').join(' ')}"/><line x1="0" x2="16" y1="${TOP+30}" y2="${TOP+30}" stroke="#ea580c" stroke-width="2" stroke-dasharray="7 3"/><text x="20" y="${TOP+35}">200일선</text>`;
  days.forEach((d,i)=>{if(t.n[d])s+=`<circle cx="${X(i)}" cy="${Y(px[i])}" r="2.6" fill="#2563eb"/>`;});
  const RC=v=>v>=50?'#0aac23':v>=30?'#f2a600':'#dc3c3d',BM=B?Math.max(60,Math.ceil(Math.max(...days.map(d=>B[d]?B[d][0]:0))/10)*10):100,Z=v=>BY-v/BM*BH;   // 50% 이상 상승 우세 / 30% 미만 하락 우세
  if(B){s+=`<text class="b" x="0" y="${BY-BH+12}">상승 종목</text><text class="b" x="0" y="${BY-BH+29}">비율</text>`;
    [0,30,50].forEach(v=>s+=`<line x1="${L}" x2="${W-R}" y1="${Z(v)}" y2="${Z(v)}" stroke="${v?'#94a3b8':'#e2e8f0'}"${v?' stroke-dasharray="6 4"':''}/><text class="m" x="${W}" y="${Z(v)+4}" text-anchor="end">${v}%</text>`);
    days.forEach((d,i)=>{const b=B[d];if(b)s+=`<rect x="${(X(i)-bw/2).toFixed(1)}" y="${Z(b[0]).toFixed(1)}" width="${bw.toFixed(1)}" height="${(BY-Z(b[0])).toFixed(1)}" fill="${RC(b[0])}"/>`;});}
  names.forEach((nm,k)=>{const y=Y0+(k+1)*LH-3,v=days.map(d=>t.n[d]?t.n[d][k]:undefined),mx=Math.max(0,...v.filter(x=>x!=null));
    s+=`<text x="0" y="${y-5}"${k<2?' class="b"':''}>${nm}</text><line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="#e2e8f0"/>`;
    v.forEach((x,i)=>{if(x==null)return;const h=x?Math.max(2.5,x/mx*(LH-6)):1;   // 0 은 바닥에 얇은 선, 기록 없는 날은 빈칸
      s+=`<rect x="${(X(i)-bw/2).toFixed(1)}" y="${(y-h).toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${!x?'#94a3b8':k<2?'#475569':k<2+M.nbuy?'#f97316':'#8b5cf6'}"/>`;});
    s+=`<text class="b" id="pv${k}" x="${W-R+(small?40:38)}" y="${y-5}" text-anchor="end"></text>`+(small?'':`<text class="m" x="${W}" y="${y-5}" text-anchor="end">최고 ${mx}</text>`);});
  for(let i=n-1,p=1e9;i>=0;i--)if(p-X(i)>=62){p=X(i);s+=`<text class="m" x="${X(i)}" y="${H-3}" text-anchor="middle">${md(days[i])}</text>`;}
  s+=`<line id="pc" y1="${TOP}" y2="${H-16}" stroke="#0f172a" stroke-dasharray="3 3" opacity=".55"/>`;
  P.innerHTML='<div class="chips">'+M.scans.filter(c=>(window.TRT||{})[c.name]).map(c=>`<button data-m="${c.name}"${c.name===popM?' class="on"':''}>${c.name}</button>`).join('')+'</div>'+(B?'<div class="rt" id="rt"></div>':'')+
    `<svg width="${W}" height="${H}"><g>${s}</g><text class="b" id="pd" x="${W-R}" y="11" text-anchor="end"></text></svg><div class="note">오른쪽 굵은 숫자 = 점선 날짜의 종목수. 막대 높이는 신호마다 자기 최고치 기준. 빈칸 = 스캔 기록 없음.${B?'<br>상승 종목 비율 = 200일 평균선 위에 있는 종목의 비율(스캔과 상관없이 일봉으로 계산). 지금 시장 상태를 보는 숫자이며 앞으로의 예측은 아닙니다.':''}</div>`;
  const at=i=>{const d=days[i],c=t.n[d];$('pd').textContent=`${md(d)}  ${fmt(px[i])}`+(c?'':'  (스캔 기록 없음)');
    $('pc').setAttribute('x1',X(i));$('pc').setAttribute('x2',X(i));names.forEach((_,k)=>$('pv'+k).textContent=c&&c[k]!=null?c[k]:'-');
    if(!B)return;const b=B[d],o=b&&B[all[all.indexOf(d)-5]],g=o?b[0]-o[0]:0;
    $('rt').innerHTML=b?`<b>${Math.round(b[0])}%</b><strong style="color:${b[0]>=50?'#15803d':b[0]>=30?'#a16207':'#b91c1c'}">${b[0]>=50?'상승 우세':b[0]>=30?'중간':'하락 우세'}${!o?'':g>=3?' · 좋아지는 중 ↗':g<=-3?' · 나빠지는 중 ↘':' · 비슷 →'}</strong><span>${md(d)} ${popM} ${b[2]}종목 중 ${b[1]}개가 200일선 위${o?` (5거래일 전 ${Math.round(o[0])}%)`:''}</span>${ma[i]?`<span>${t.ix} ${fmt(px[i])} · 200일선 ${fmt(ma[i])}보다 <i style="color:${px[i]>=ma[i]?'#15803d':'#b91c1c'}">${Math.abs((px[i]/ma[i]-1)*100).toFixed(1)}% ${px[i]>=ma[i]?'위':'아래'}</i></span>`:''}`:`<b>-</b><span>${md(d)} 아직 계산 전</span>`;};
  at(last<0?n-1:last);
  P.querySelector('svg').onpointermove=P.querySelector('svg').onpointerdown=e=>{const x=e.clientX-P.querySelector('svg').getBoundingClientRect().left;
    if(x>=L&&x<=W-R)at(Math.max(0,Math.min(n-1,Math.floor((x-L)/step))));};
}
function trendOff(){if(!popBack)return;popBack=null;$('pop').hidden=true;$('tr').classList.remove('on');$('grid').hidden=false;}
$('tr').onclick=()=>{
  if(popBack){const b=popBack;trendOff();$('board').hidden=b.board;$('back').hidden=b.back;$('cnt').textContent=b.cnt;scrollTo(0,b.y);if(innerWidth!==b.w)dispatchEvent(new Event('resize'));if(b.re)show();else want();return;}
  if(!window.TRT)return;
  popBack={w:innerWidth,board:$('board').hidden,back:$('back').hidden,cnt:$('cnt').textContent,y:scrollY};
  if(src)popM=src;else{const c=M.scans.find(c=>c.m===$('mk').value);if(c&&M.scans.find(x=>x.name===popM).m!==c.m)popM=c.name;}   // 보던 시장부터
  $('board').hidden=true;$('grid').hidden=true;$('back').hidden=true;$('cnt').textContent='';$('tr').classList.add('on');$('pop').hidden=false;
  scrollTo(0,0);trend();
};
$('pop').addEventListener('click',e=>{const b=e.target.closest('button');if(b){popM=b.dataset.m;trend();}});
let pw=0;addEventListener('resize',()=>{if(popBack&&innerWidth!==pw){pw=innerWidth;trend();}});

// ── 차트 ──
const TS={L:'LIME',G:'GREEN',P:'PURPLE',R:'RED'};
function rowsOf(it){
  if(it.d)return it.d;
  const D=(window.TRD||{})[it.m],p=D&&D.sym[it.s];if(!p)return it.d=[];
  const k=10**p.p,out=[];let c=0;
  for(let i=0;i<p.c.length;i++){c+=p.c[i];
    const r=[D.days[Array.isArray(p.d)?p.d[i]:p.d+i],(c+p.o[i])/k,(c+p.h[i])/k,(c+p.l[i])/k,c/k,p.v[i]];
    if(TS[p.t[i]])r.push(TS[p.t[i]]);out.push(r);}
  return it.d=out;
}
function show(){
  trendOff();
  startGrid();
  const mk=$('mk').value,sg=$('sg').value;
  $('board').hidden=true;$('back').hidden=false;
  const list=ITEMS.filter(i=>hit(i,mk,src,sg));
  $('cnt').textContent=(src?src+' · ':'')+(sg==='EACH'?'신호별 · ':sg==='BUY'?'매수신호 · ':sg?sg+' · ':'')+list.length+'종목';
  document.documentElement.style.setProperty('--bar',document.querySelector('.bar').offsetHeight+'px');
  const add=(it,k)=>{
    // 미국·코인 = 티커(안 잘림) → 러 배지 → 이름(길면 잘림). 한국 = 닥 배지 → 이름 → 코드
    const tk=it.m==='KR'?'':it.m==='UP'?it.s.replace(/KRW$/,''):it.m==='BN'?it.s.replace(/USDT(\.P)?$/,''):it.s;
    const d=rowsOf(it),nm=!tk?it.n+' '+it.s:it.n===it.s?'':it.n.split(' / ')[0];
    const c=newCard(k,d,it.m==='KR'||(it.m==='UP'&&d.length>0&&d.at(-1)[4]>=100),(tk?'<span class="tk"></span>':'')+(it.src.includes('코스닥150')?'<span class="mk dak" title="코스닥">닥</span>':'')+
     (it.src.includes('러셀2000')?'<span class="mk rus" title="러셀2000">러</span>':'')+'<span class="nm"></span>'+it.sig.map(s=>`<span class="bdg">${s}</span>`).join(''),it.last);
    if(tk)c.querySelector('.tk').textContent=tk;
    c.querySelector('.nm').textContent=nm;c.querySelector('.chart-title').title=(tk?tk+' ':'')+nm+' / '+it.src.join(', ');};
  if(sg!=='EACH')list.forEach(add);
  else M.sigs.forEach(s=>{                    // 신호 이름 -> 그 신호 차트들 -> 다음 신호 ... (신호가 여럿인 종목은 여러 번 나온다)
    const g=list.filter(i=>i.sig.includes(s));if(!g.length)return;
    const h=document.createElement('div');h.className='sec';h.innerHTML=s+` <span>${g.length}종목</span>`;$('grid').appendChild(h);g.forEach(add);});
  scrollTo(0,0);tick();
}
function home(){trendOff();clear();done=true;src='';$('board').hidden=false;$('back').hidden=true;$('cnt').textContent='';options('','');scrollTo(0,0);}
const pick=()=>$('mk').value||$('sg').value?show():home();
$('mk').onchange=()=>{src='';options($('mk').value,$('sg').value);pick();};
$('sg').onchange=pick;$('back').onclick=home;

// meta 는 늘 새로 받고(주소에 현재시각), 시장별 일봉은 내용이 바뀐 것만 새로 받는다
load('tr_chart_data/meta.js?t='+Date.now()).then(()=>{
  M=window.TRM;ITEMS=M.items;BUYS=new Set(M.sigs.slice(0,M.nbuy));
  const late=M.scans.filter(c=>isOld(c.at)).map(c=>c.name);
  $('upd').innerHTML='📡 업데이트: '+M.made+(late.length?` <span class="old">⚠ 지난 데이터: ${late.join(', ')}</span>`:' · 전 시장 최신');
  table();options('','');
  load('tr_chart_data/trend.js?v='+M.tv).catch(()=>{});      // 못 받아도 표·차트는 그대로 쓴다
  return Promise.all(Object.keys(M.ver).map(m=>load('tr_chart_data/'+m+'.js?v='+M.ver[m])));
}).then(()=>{ITEMS.forEach(i=>delete i.d);if(popBack)popBack.re=popBack.board;else if($('board').hidden)show();})
 .catch(u=>{$('upd').innerHTML='<span class="old">데이터를 못 불러왔습니다. 새로고침해 주세요. ('+u+')</span>';});
</script></body></html>
"""

if __name__ == "__main__":
    sys.exit(main())
