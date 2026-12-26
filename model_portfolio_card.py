# -*- coding: utf-8 -*-
"""주문 게시판(order.html) 오른쪽 레일의 '1억 모델 포트' 카드 (2026-12-26).

가상 모델이다. 실제 잔고·주문과 무관하고, 이 파일은 아무것도 주문하지 않는다.
목표 비중 W 는 고정이고, '지금 투입'은 각 전략이 이미 만들어 둔 신호 파일을 읽어서 계산한다.
  통합ETF  = 0order/00_totaletf_target_weights.json   (투자비중·종목)
  QLD·ZVOL·SVXY = report-us/vix_etf_state.json         (level buy/hold = 투입, 그 외 = 현금)
  BTC·ETH  = coin/0order/btceth_regime_v6_daily.jsonl  (target_w, BTC 70 : ETH 30)
읽지 못한 항목은 '데이터 없음'으로 두고 나머지는 계속 그린다.
"""
import csv
import json
import math
import re
import sys
from datetime import datetime
from html import escape
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent

TOTAL = 10000                                   # 만원 (= 1억)
W = {"ETF": 45, "QLD": 20, "ZVOL": 5, "SVXY": 5, "COIN": 10, "CASH": 15}
COIN_SPLIT = (("BTC", 0.7), ("ETH", 0.3))
NAME = {"ETF": "통합ETF", "QLD": "QLD", "ZVOL": "ZVOL", "SVXY": "SVXY", "COIN": "BTC·ETH", "CASH": "현금"}
SHORT = {**NAME, "COIN": "코인"}
COLOR = {"ETF": "#257de0", "QLD": "#f47230", "ZVOL": "#00b894", "SVXY": "#f2a600", "COIN": "#ee7fac", "CASH": "#bdc3c7"}
INK = {"SVXY": "#0b0b0b"}                       # 노랑 위 글자만 검정
R, SW = 33.075, 31.85                           # asset_donut 과 같은 링
C = 2 * math.pi * R
NO_DATA = "데이터 없음"


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _fx():
    """원달러. fx_rate.json → 8042 잔고 환율 → None(수량만 비움)."""
    for path, pick in ((BASE / "fx_rate.json", lambda d: d["usdkrw"]),
                       (BASE / "holdings_8042.json", lambda d: d["us_summary"]["rate"])):
        try:
            v = float(pick(_json(path)))
            if v > 0:
                return v
        except Exception:                       # noqa: BLE001
            continue
    return None


def _close(ticker, bar):
    """미국 ETF 마지막 종가. 캐시가 신호 날짜(bar)보다 묵었을 때만 새로 받는다."""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import vix_data
        df = vix_data.etf_raw(ticker, refresh=False)
        if df.empty or str(df.index[-1].date()) < bar:
            df = vix_data.etf_raw(ticker, refresh=True)
        return float(df["close"].iloc[-1])
    except Exception as e:                      # noqa: BLE001
        print(f"[모델 포트] {ticker} 종가 없음 → 수량 비움: {e}")
        return None


def _shares(man, price, rate):
    return f"{int(man * 1e4 / (price * rate)):,}주" if price and rate else ""


def _age_tag(day, limit):
    """신호가 limit 일보다 묵었으면 날짜를 붙인다 (며칠 안 돌린 날 옛 신호를 오늘 것으로 보지 않게)."""
    d = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    return f" ({d.month}/{d.day})" if (datetime.now() - d).days > limit else ""


def _kr_names():
    try:
        with open(ROOT / "0txt" / "total_top30.csv", encoding="utf-8-sig", newline="") as f:
            return {r["티커"].strip(): r["산업"].split("(")[0].strip() for r in csv.DictReader(f)}
    except Exception:                           # noqa: BLE001
        return {}


def _etf(amt, fx):
    d = _json(ROOT / "0order" / "00_totaletf_target_weights.json")
    names, subs = None, []
    for t in d.get("targets") or []:
        man, kr = amt * float(t["target_pct"]) / 100, t.get("market") == "KR"
        if man <= 0:
            continue
        label = t["ticker"]
        if kr:
            names = _kr_names() if names is None else names
            label = names.get(label) or label
        lev = 2 if t.get("is_lev2") else 1
        subs.append((label + (" 2x" if lev == 2 else ""), man, _shares(man, t.get("ref_price"), 1 if kr else fx), lev))
    return subs, f"{sum(s[1] for s in subs) / amt * 100:.0f}% 투자" + _age_tag(d["generated_at"], 4)


def _signal_text(r):
    """vix_etf_state 행 → 표에 들어갈 짧은 문구."""
    hold, text, level = r["hold"], r["exit"], r["level"]
    md = re.findall(r"\d{1,2}/\d{1,2}", text)
    if level in ("buy", "sell"):
        return text.replace("전량 ", "")
    if r["ticker"] == "QLD" and md:
        return f"{hold} · {md[-1]} 판정"
    if level == "hold":
        return f"{hold} · ~{md[-1]}" if md else hold
    if hold == "대기":
        return "대기 · " + text.split(" 시 ")[0].replace(" 신호", "").replace(" 돌파", "↑")
    return text


def load():
    fx = _fx()
    amt = {k: TOTAL * w / 100 for k, w in W.items()}
    now, sig, qty, subs, bar = {k: 0.0 for k in W}, {k: NO_DATA for k in W}, {}, [], None
    try:
        subs, sig["ETF"] = _etf(amt["ETF"], fx)
        now["ETF"] = sum(s[1] for s in subs)
    except Exception as e:                      # noqa: BLE001
        subs = []
        print(f"[모델 포트] 통합ETF 목표 읽기 실패: {e}")
    try:
        state = _json(BASE / "vix_etf_state.json")
        bar = state["bar"]
        for r in state["rows"]:
            k = r["ticker"]
            if k not in ("QLD", "ZVOL", "SVXY"):
                continue                        # VX선물은 이 모델에 없음
            sig[k] = _signal_text(r)
            if r["level"] in ("buy", "hold"):
                now[k] = amt[k]
                qty[k] = _shares(amt[k], _close(k, bar), fx)
    except Exception as e:                      # noqa: BLE001
        print(f"[모델 포트] VIX·QLD 신호 읽기 실패: {e}")
    try:
        lines = (ROOT / "coin" / "0order" / "btceth_regime_v6_daily.jsonl").read_text(encoding="utf-8").splitlines()
        v = json.loads([x for x in lines if x.strip()][-1])
        w = float(v["target_w"])
        now["COIN"] = amt["COIN"] * w
        sig["COIN"] = f"{'중립' if v['color'] == '-' else v['color']} {w * 100:.0f}%" + _age_tag(v["day"], 3)
    except Exception as e:                      # noqa: BLE001
        print(f"[모델 포트] 코인 국면 읽기 실패: {e}")
    inv = sum(now.values())
    now["CASH"], sig["CASH"] = TOTAL - inv, "대기자금 포함"
    expo = (inv + now["QLD"] + sum(m * (lev - 1) for _, m, _, lev in subs)) / TOTAL * 100
    return dict(amt=amt, now=now, sig=sig, qty=qty, subs=subs, bar=bar, inv=inv, expo=expo)


def _donut(vals, title, hole):
    tot, acc, seg, lab = sum(vals.values()), 0.0, "", ""
    for k, v in vals.items():
        p = v / tot * 100
        if p <= 0:
            continue
        ln = C if p > 99.9 else max(p / 100 * C - 0.9, 0.5)
        seg += (f'<circle cx="50" cy="50" r="{R}" fill="none" stroke="{COLOR[k]}" stroke-width="{SW}" '
                f'stroke-dasharray="{ln:.3f} {C - ln:.3f}" stroke-dashoffset="{-acc / 100 * C:.3f}">'
                f'<title>{NAME[k]} {p:.1f}% · {v:,.0f}만원</title></circle>')
        a = (acc + p / 2) / 100 * 2 * math.pi - math.pi / 2
        cos, sin, ink = math.cos(a), math.sin(a), INK.get(k, "#fff")
        x, y = 50 + R * cos, 50 + R * sin
        acc += p
        if p >= 9:
            lab += (f'<text class="mp-l" x="{x:.1f}" y="{y - 4:.1f}" fill="{ink}">{SHORT[k]}</text>'
                    f'<text class="mp-l" x="{x:.1f}" y="{y + 4.6:.1f}" fill="{ink}">{p:.0f}%</text>')
        elif p < 4.5 and sin > 0.8:             # 아주 얇고 아래쪽이면 링 바깥
            lab += f'<text class="mp-l mp-o" x="{50 + 54.5 * cos:.1f}" y="{51.5 + 54.5 * sin:.1f}">{SHORT[k]} {p:.0f}%</text>'
        elif p >= 4.5:                          # 얇은 조각은 반지름 방향으로 눕힌다. 더 얇으면 글씨가 겹쳐 표에만 둔다
            deg = math.degrees(a) + (180 if cos < 0 else 0)
            lab += (f'<text class="mp-l mp-s" x="{x:.1f}" y="{y:.1f}" fill="{ink}" '
                    f'transform="rotate({deg:.1f} {x:.1f} {y:.1f})">{SHORT[k]} {p:.0f}%</text>')
    return (f'<div class="mp-u"><div class="mp-t">{title}</div><svg viewBox="-4 -2 108 113">'
            f'<g transform="rotate(-90 50 50)">{seg}</g>{lab}<text class="mp-h" x="50" y="51">{hole}</text></svg></div>')


def build_model_card_html():
    d = load()
    now, inv_pct = d["now"], d["inv"] / TOTAL * 100
    man = lambda v: f"{v:,.0f}" if round(v) else "-"
    pct = lambda v: f"{v / TOTAL * 100:.1f}%"
    sub = lambda t, m, q="": (f'<tr class="mp-sub"><td>{escape(t)}</td><td></td><td></td><td></td>'
                              f'<td>{man(m)}</td><td>{pct(m)}</td><td>{q}</td></tr>')
    rows = ""
    for k in W:
        rows += (f'<tr{"" if now[k] else chr(32) + "class=" + chr(34) + "mp-off" + chr(34)}>'
                 f'<td><i style="background:{COLOR[k]}"></i>{NAME[k]}</td><td>{W[k]}%</td><td>{man(d["amt"][k])}</td>'
                 f'<td class="mp-sig">{escape(d["sig"][k])}</td><td class="mp-b">{man(now[k])}</td><td>{pct(now[k])}</td>'
                 f'<td>{d["qty"].get(k, "")}</td></tr>')
        if k == "ETF":
            rows += "".join(sub(t, m, q) for t, m, q, _ in d["subs"])
        elif k == "COIN" and now[k]:
            rows += "".join(sub(t, now[k] * s) for t, s in COIN_SPLIT)
    rows += (f'<tr class="mp-sum"><td>합계</td><td>100%</td><td>{TOTAL:,}</td><td class="mp-sig">투자 중</td>'
             f'<td class="mp-b">{man(d["inv"])}</td><td>{inv_pct:.1f}%</td><td></td></tr>')
    when = f"{int(d['bar'][5:7])}/{int(d['bar'][8:10])} 종가 신호 · " if d["bar"] else ""
    return (f'<style>{MODEL_CSS}</style><div class="mp-card">'
            f'<div class="mp-head"><b>🏦 1억 모델 포트</b><span>가상 · {when}만원</span></div>'
            f'<div class="mp-top">{_donut(d["amt"], "목표 배분", "1억")}{_donut(now, "지금 신호대로", f"{inv_pct:.0f}%")}</div>'
            '<table class="mp-tb"><thead><tr><th>구성</th><th>목표</th><th>금액</th><th>지금 신호</th>'
            f'<th>투입</th><th>비중</th><th>수량</th></tr></thead><tbody>{rows}</tbody></table>'
            f'<div class="mp-foot">QLD 2배 반영 실질 노출 <b>{d["expo"]:.0f}%</b> · 2022~2026 계산값 연 <b>16%</b>, '
            '최대낙폭 <b>-9%</b><br>실제 보유·주문이 아닌 모델입니다</div></div>')


MODEL_CSS = r"""
.mp-card { background:#fff; padding:9px 10px 8px; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,.1); box-sizing:border-box; width:100%; max-width:430px; }
.mp-head { display:flex; justify-content:space-between; align-items:baseline; gap:8px; margin-bottom:4px; white-space:nowrap; }
.mp-head b { font-size:1.02rem; color:#2c3e50; } .mp-head span { font-size:11px; color:#777; }
.mp-top { display:flex; justify-content:center; gap:10px; }
.mp-u { flex:0 1 172px; min-width:0; text-align:center; }
.mp-t { font-size:12.5px; font-weight:bold; color:#2c3e50; line-height:1.2; }
.mp-u svg { width:100%; display:block; font-family:inherit; }
.mp-l { font-size:7.6px; font-weight:bold; text-anchor:middle; dominant-baseline:central; pointer-events:none; }
.mp-s { font-size:6.2px; } .mp-o { font-size:7px; fill:#444; }
.mp-h { font-size:11.5px; font-weight:bold; fill:#2c3e50; text-anchor:middle; dominant-baseline:central; }
.mp-tb { width:100%; border-collapse:collapse; font-size:12px; line-height:1.15; margin-top:4px; color:#2c3e50; font-variant-numeric:tabular-nums; }
.mp-tb th { background:#f1f3f5; color:#555; font-weight:bold; font-size:11px; padding:3px 4px; text-align:right; }
.mp-tb td { padding:2.5px 4px; border-bottom:1px solid #f0f0f0; text-align:right; white-space:nowrap; }
.mp-tb th:first-child, .mp-tb td:first-child { text-align:left; padding-left:3px; font-weight:bold; }
.mp-tb th:nth-child(4), .mp-tb td.mp-sig { text-align:left; padding-left:10px; font-size:11.5px; color:#555; }
.mp-tb i { display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:5px; vertical-align:-0.5px; }
.mp-tb .mp-b { font-weight:bold; } .mp-tb .mp-off td:not(:first-child) { color:#737a80; }
.mp-tb .mp-sub td { color:#666; font-size:11.5px; border-bottom-color:#f7f7f7; padding-top:1.5px; padding-bottom:1.5px; }
.mp-tb .mp-sub td:first-child { padding-left:20px; font-weight:normal; }
.mp-tb .mp-sum td { border-top:1.5px solid #cfd4d9; border-bottom:none; font-weight:bold; }
.mp-foot { font-size:11px; color:#666; line-height:1.45; margin-top:4px; }
@media (max-width:480px) {
  .mp-card { padding:8px; } .mp-tb { font-size:11px; } .mp-tb th, .mp-tb td { padding-left:2px; padding-right:2px; }
  .mp-tb th:nth-child(4), .mp-tb td.mp-sig { padding-left:6px; font-size:10.5px; } .mp-tb .mp-sub td { font-size:10.5px; }
}
"""

if __name__ == "__main__":
    print({k: v for k, v in load().items() if k != "amt"})
