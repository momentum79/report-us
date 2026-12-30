# -*- coding: utf-8 -*-
r"""바이낸차트 게시판 (2026-12-26) - 바이낸스 TradFi 거래대금 순위표 + 티커에 마우스를 올리면 본주 차트 + '차트 표시' 버튼.

    python make_binance_chart.py            ->  binance_chart.html
    python make_binance_chart.py --daily    오늘 이미 만들었고 순위도 그대로면 건너뜀 (tr_after_scan.py 가 부른다)

- 표 = scan/binance_tradfi_rank.py 결과(binance_tradfi_rank.json, 주말 마스터가 갱신)에서 7일 평균 거래대금 1,000억 이상만.
- 차트 = chart_popup_v4 (일봉+주봉). 본주 후보의 최근 종가가 코인 가격과 맞을 때만 본주를 쓰고,
  본주가 없거나(금·원유 등) 가격이 안 맞으면 바이낸스 코인 차트를 쓴다. 이름만 같은 다른 종목이 붙는 걸 막는다.
- '차트 표시' 버튼 = 표의 종목 전부를 TR차트처럼 4열로. 화면 코드는 make_tr_chart.chart_core(), 일봉은 호버 차트에 실린 것을 같이 쓴다.
- 일봉은 매번 새로 받고 공용 캐시(cache/*.parquet)는 읽지도 쓰지도 않는다.
종료코드: 0 정상·건너뜀 / 1 데이터를 못 받아 게시판을 안 바꿈 (회사망은 바이낸스가 막혀 늘 1 -> 집에서 만든 것이 유지된다)
"""
import csv
import html
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = Path(__file__).resolve().parent
sys.path[:0] = [str(BASE), str(BASE.parent)]
import pandas as pd                                    # noqa: E402
import requests                                        # noqa: E402
from board_nav import nav_items                        # noqa: E402

RANK = BASE / "binance_tradfi_rank.json"
OUT = BASE / "binance_chart.html"
KR_CSV = BASE.parent / "korea" / "kr.csv"
MIN_EOK = 1000                                         # 7일 평균 거래대금 하한(억원) - 사용자 지정
KEEP_DAILY = 400                                       # 화면에 싣는 일봉 수 (고점X 표시에 약 280봉 필요)
MATCH = 0.10                                           # 본주 종가와 코인 종가 차이 허용폭 (실측은 1% 안팎)
COLS = ["Open", "High", "Low", "Close", "Volume"]
# 미국은 코인 이름이 곧 티커, 한국은 kr.csv 에서 이름으로 찾는다. 여기는 그 둘로 못 찾는 것만.
FIXED = {"KODEX200": "069500.KS", "MINIMAX": "0100.HK", "ZHIPU": "2513.HK", "TENCENT": "0700.HK", "XIAOMI": "1810.HK",
         "BYD": "1211.HK", "MEITUAN": "3690.HK", "KUAISHOU": "1024.HK", "POPMART": "9992.HK"}
HKD = 7.78                                             # 달러 고정환율제라 상수로 충분하다 (가격 대조에만 씀)

# 이 게시판만의 팝업 동작 (2026-12-30 사용자 요청). chart_popup_v4 코드 맨 끝에 붙어 같은 이름의 함수를 바꿔 끼운다 - 다른 게시판은 그대로.
# 자리 = 위쪽 고정, '당일' 열 바로 오른쪽(티커·당일을 안 가림). 크기 = 남는 자리에 맞춰 자동이라 집·회사 모니터가 달라도 안 잘린다.
# 창 너비 1000px 이하(폰·태블릿)는 원래 화면 그대로.
DOCK_JS = r"""
const DOCK={top:8,gap:10,edge:8,max:1.6,tall:1.08};      // max=원래 크기(가로 1060)의 최대 배율, tall=가로보다 세로를 조금 더 키우는 비율
function dock(){
  const st=pop.style,cc=pop.querySelectorAll('.cchart'),rc=pop.querySelectorAll('.rchart'),em=pop.querySelector('.empty');
  const size=(c,r)=>{cc.forEach(e=>e.style.height=c);rc.forEach(e=>e.style.height=r);};
  if(window.innerWidth<=1000){st.width=st.maxHeight=st.left=st.top='';size('','');return;}
  const left=Math.ceil(document.querySelector('.tbl th:nth-child(3)').getBoundingClientRect().right)+DOCK.gap;
  const maxH=window.innerHeight-DOCK.top-DOCK.edge;
  st.transform='none';st.left=left+'px';st.top=DOCK.top+'px';st.maxHeight=maxH+'px';
  size('300px','100px');if(em)em.style.display='none';
  const frame=pop.offsetHeight-400,fitH=(maxH-frame)/400;  // 제목줄·라벨을 뺀, 차트가 쓸 수 있는 높이
  const kw=Math.min((window.innerWidth-left-DOCK.edge)/1060,DOCK.max,fitH*1.15),kh=Math.min(kw*DOCK.tall,fitH);
  st.width=Math.floor(1060*kw)+'px';size(Math.floor(300*kh)+'px',Math.floor(100*kh)+'px');
  if(em){em.style.display='';em.style.height=Math.floor(400*kh)+'px';}
}
placePop=function(){};                                     // 마우스를 따라가지 않는다
const showBase=showChart;let shown=['',''];
showChart=function(tk,name){
  if(!name&&shown[0]===tk)name=shown[1];                  // a키·창 크기 변경 때도 제목에 종목명 유지
  shown=[tk,name];
  dock();showBase(tk,name);
  if(pop.querySelector('.empty'))dock();
  document.querySelectorAll('td.tk').forEach(td=>td.parentNode.classList.toggle('cur',codeFromEl(td)===tk));
};
// 팝업이 티커에서 떨어져 있으므로 건너갈 시간을 준다 (원래 0.22초)
scheduleClose=function(){cancelClose();closeTimer=setTimeout(()=>{if(!pinned)closePop();},700);};
// s·d 로 넘길 때 표가 스크롤되면 마우스가 가만히 있어도 '마우스 들어옴'이 생겨 엉뚱한 종목으로 튄다 -> 실제로 움직였을 때만 받는다
let mx=-1,my=-1,keyed=false;
document.addEventListener('keydown',()=>{keyed=true;},true);
document.addEventListener('mousemove',e=>{if(e.clientX!==mx||e.clientY!==my){mx=e.clientX;my=e.clientY;keyed=false;}},true);
document.addEventListener('mouseenter',e=>{
  if(keyed&&e.clientX===mx&&e.clientY===my&&e.target.matches&&e.target.matches(TRIGGER_SELECTOR))e.stopPropagation();},true);
const unpinBase=unpinOnMove;
unpinOnMove=function(e){                                   // 티커 위에서 손이 살짝 움직인 것으로는 안 닫는다
  if(keyed||(e.target.closest&&e.target.closest(TRIGGER_SELECTOR)))return;
  document.removeEventListener('mousemove',unpinOnMove);unpinBase(e);};
"""


def underlying(items):
    """코인 티커 -> 본주 야후 심볼 후보 (없으면 빠진다)"""
    with KR_CSV.open(encoding="utf-8-sig", newline="") as f:
        kr = {r["종목명"].strip(): r["티커"].strip().zfill(6) + (".KQ" if (r.get("시장") or "").strip() == "kosdaq" else ".KS")
              for r in csv.DictReader(f)}
    out = {}
    for i in items:
        b, u = i["base_asset"], i["underlying_type"]
        y = FIXED.get(b) or (b if u == "EQUITY" else kr.get(i["name"]) if u == "KR_EQUITY" else None)
        if y:
            out[i["ticker"]] = y
    return out


def coin_daily(sym):
    r = requests.get("https://fapi.binance.com/fapi/v1/klines", params={"symbol": sym, "interval": "1d", "limit": 1100}, timeout=10)
    r.raise_for_status()
    rows = r.json()
    ix = pd.to_datetime([f"{datetime.fromtimestamp(x[0] / 1000, timezone.utc):%Y-%m-%d}" for x in rows])
    return pd.DataFrame([[float(v) for v in x[1:6]] for x in rows], index=ix, columns=COLS)


def stock_daily(syms):
    """야후 수정주가 3년치. {심볼: DataFrame}"""
    import yfinance as yf
    if not syms:
        return {}
    raw = yf.download(syms, start=(date.today() - timedelta(days=1105)).isoformat(), end=(date.today() + timedelta(days=1)).isoformat(),
                      auto_adjust=True, progress=False, threads=8, group_by="ticker")
    out = {}
    for s in syms:
        try:
            df = raw[s][COLS].dropna()
        except KeyError:
            continue
        if len(df):
            df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
            out[s] = df
    return out


def same_price(coin, stock, fx):
    """같은 날짜 종가 비율(최근 5일 중앙값)이 1 근처인가"""
    both = coin["Close"].mul(fx).div(stock["Close"]).dropna().tail(5)
    return len(both) > 0 and abs(both.median() - 1) <= MATCH


def pct(item, key):
    v = item.get("return_" + key)
    if v is None:
        return '<td class="na">N/A</td>'
    warn = '<b class="wn" title="기간 안에 주식분할 등으로 가격이 끊겨 맞지 않는 수익률입니다">!</b>' if key in (item.get("return_warnings") or {}) else ""
    return f'<td class="{"up" if v > 0 else "dn" if v < 0 else ""}">{v:+,.1f}%{warn}</td>'


def day_cell(sym, coin):
    """당일 등락률(KST 09:00 시작가 대비). 여기 값은 만든 시각 기준이고, 페이지가 열리면 브라우저가 새 값으로 바꾼다."""
    if coin is None or coin.empty:
        return f'<td class="d1 na" data-sym="{sym}">N/A</td>'
    o, c = coin["Open"].iloc[-1], coin["Close"].iloc[-1]
    v = (c / o - 1) * 100
    return f'<td class="d1 {"up" if v > 0 else "dn" if v < 0 else ""}" data-sym="{sym}">{v:+,.1f}%</td>'


def main() -> int:
    t0 = time.time()
    rank = json.loads(RANK.read_text(encoding="utf-8"))
    meta = rank["metadata"]
    mark = f"<!-- built:{date.today()} rank:{meta['generated_at']} -->"
    if "--daily" in sys.argv and OUT.exists() and mark in OUT.read_text(encoding="utf-8"):
        print("[OK] 바이낸차트: 오늘 이미 만들었음 - 건너뜀")
        return 0
    items = [i for i in rank["items"] if (i.get("avg7_amount_eok") or 0) >= MIN_EOK]
    if not items:
        print("[실패] 거래대금 1,000억 이상 종목이 없음 - 게시판을 안 바꿉니다")
        return 1
    try:
        coin_daily(items[0]["ticker"])                 # 회사망처럼 막힌 곳이면 여기서 바로 끝낸다
    except (requests.RequestException, ValueError) as exc:
        print(f"[실패] 바이낸스 접속 안 됨 - 게시판을 안 바꿉니다 ({type(exc).__name__})")
        return 1

    def one(sym):
        try:
            return sym, coin_daily(sym)
        except Exception as exc:                       # noqa: BLE001
            print(f"  [코인 일봉ERR] {sym}: {exc}")
            return sym, None
    with ThreadPoolExecutor(6) as ex:
        coins = dict(ex.map(one, [i["ticker"] for i in items]))
    want = underlying(items)
    stocks = stock_daily(sorted(set(want.values())))

    ohlcv, market, links, rows, as_coin, empty = {}, {}, {}, [], [], []
    for i in items:
        sym, y = i["ticker"], want.get(i["ticker"])
        coin, stock = coins.get(sym), stocks.get(y)
        fx = meta["usd_krw_rate"] if y and y[-3:] in (".KS", ".KQ") else HKD if y and y.endswith(".HK") else 1
        if coin is not None and stock is not None and same_price(coin, stock, fx):
            code, mk = (y[:6], "KR") if y[-3:] in (".KS", ".KQ") else (y, "US")
            ohlcv[code], what = stock, "본주"
            if y.endswith(".HK"):
                links[code] = "https://finance.yahoo.com/quote/" + y
        else:
            if y:
                print(f"  [주의] {sym}: 본주 후보 {y} {'가격이 안 맞음' if stock is not None and coin is not None else '일봉 없음'} -> 코인 차트")
            code, mk, what = sym, "COIN", "바이낸스 코인"
            links[code] = "https://www.binance.com/en/futures/" + sym
            as_coin.append(sym)
            if coin is None or coin.empty:
                empty.append(sym)
            else:
                ohlcv[code] = coin
        market[code] = mk
        name = html.escape(i["name"])
        rows.append(f'<tr><td>{i["rank"]}</td><td class="tk" data-ticker="{code}" data-v4-market="{mk}" data-name="{name} · {what}">{sym}</td>'
                    + day_cell(sym, coin)
                    + f'<td class="l">{name}</td><td class="l">{html.escape(i["category"])}</td>'
                    + "".join(pct(i, k) for k in ("1w", "1m", "3m", "6m", "12m"))
                    + f'<td class="vol">{i["avg7_amount_eok"]:,.0f}</td></tr>')
    if len(empty) > len(items) * 0.3:
        print(f"[실패] 차트 데이터를 {len(empty)}/{len(items)}개 못 받음 - 게시판을 안 바꿉니다")
        return 1

    from chart_popup_v4 import build_chart_popup
    from make_tr_chart import chart_core
    popup = build_chart_popup(list(market), market_map=market, ohlcv=ohlcv, links=links, keep_daily=KEEP_DAILY, share_daily=True, extra_js=DOCK_JS)
    css, core = chart_core()
    if not core:
        print("[실패] make_us_chart_display.py 구조가 바뀌어 그리기 함수를 못 가져옴")
        return 1
    page = TEMPLATE
    for k, v in {"__MARK__": mark, "__CSS__": css, "__CORE__": core, "__NAV__": nav_items(OUT.name), "__ROWS__": "\n".join(rows), "__N__": str(len(items)),
                 "__MIN__": f"{MIN_EOK:,}", "__RANKED__": meta["generated_at"][:16],
                 "__PERIOD__": f'{meta["volume_period_start"][5:]} ~ {meta["volume_period_end"][5:]}',
                 "__MADE__": f"{datetime.now():%Y-%m-%d %H:%M}", "__POPUP__": popup}.items():
        page = page.replace(k, v)
    OUT.write_bytes(page.encode("utf-8"))
    print(f"[OK] 바이낸차트 {len(items)}종목 / 본주 {len(items) - len(as_coin)} / 코인 차트 {as_coin} / 차트 없음 {empty or '없음'} / "
          f"{len(page) / 1e6:.2f}MB / {time.time() - t0:.0f}초")
    return 0


TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="UTF-8">__MARK__
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache"><meta http-equiv="Expires" content="0">
<title>바이낸차트</title>
<style>__CSS__
.upd{font-size:13px;font-weight:700;color:#334155;margin-bottom:2px}
#vw{font-weight:700;color:#1d4ed8}
.rk{flex:none;font-weight:400;color:#64748b}
.old{color:#dc2626}
.tbl{overflow-x:auto;background:#fff;border-radius:8px;box-shadow:0 2px 8px rgba(0,0,0,.08);max-width:1000px}
/* 차트 라이브러리도 안에서 table 을 쓴다. 표 스타일은 반드시 .tbl 안으로 한정할 것 (안 그러면 폰에서 추세 배경이 가려진다) */
.tbl table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
.tbl th,.tbl td{padding:8px 12px;text-align:right;border-bottom:1px solid #eef1f5;font-variant-numeric:tabular-nums}
.tbl thead th{background:#f8fafc;color:#475569;font-size:13px}
.tbl th:first-child,.tbl td:first-child{text-align:center;color:#64748b}
.tbl .l,.tbl td.tk{text-align:left}
.tbl td.tk{font-size:inherit;font-weight:700;color:#1d4ed8;cursor:pointer}.tbl td.tk:hover{background:#dbeafe}
.tbl .up{color:#dc2626}.tbl .dn{color:#2563eb}.tbl .na{color:#94a3b8}.wn{color:#ea580c;margin-left:1px}.tbl .vol{font-weight:700}
.tbl .d1{font-weight:700}
body.v4-open .tbl tr.cur td:nth-child(-n+3){background:#dbeafe}
@media(min-width:1001px){.tbl th:nth-child(-n+3){width:1%}}   /* 앞 세 열을 글자 폭만큼만 -> 남는 폭은 고정 차트가 쓴다 */
.hint{font-size:12px;color:#64748b;margin:8px 2px;line-height:1.6}
@media(max-width:768px){.board{margin-right:-28px}}
@media(max-width:767px){.tbl table{font-size:13px}.tbl th,.tbl td{padding:8px 7px}
 .tbl th:nth-child(2),.tbl td:nth-child(2){position:sticky;left:0;z-index:1;background:#fff}.tbl thead th:nth-child(2){background:#f8fafc}}
</style></head><body>
<div class="top-nav-container"><div class="top-nav">
__NAV__
</div></div>
<h1>📊 바이낸차트 (바이낸스 TradFi 거래대금 순위)</h1>
<div class="upd" id="upd">순위: __RANKED__ · 차트: __MADE__ · 7일 평균 __MIN__억 이상 __N__종목 · 당일: <span id="d1t">__MADE__</span></div>
<div class="bar"><button id="vw">📈 차트 표시</button><span id="cnt"></span></div>
<div class="board" id="board"><div class="tbl"><table><thead><tr><th>순위</th><th class="l">티커</th><th>당일</th><th class="l">종목명</th><th class="l">분류</th><th>1W</th><th>1M</th><th>3M</th><th>6M</th><th>12M</th><th>7vol(억)</th></tr></thead>
<tbody>
__ROWS__
</tbody></table></div>
<div class="hint">티커에 마우스를 올리면(폰은 누르면) 차트가 나옵니다. 본주가 있으면 본주, 금·원유처럼 없으면 바이낸스 코인 차트입니다.<br>
당일은 한국시간 오전 9시 시작가 대비이고 1분마다 새로 받습니다(바이낸스가 막힌 곳에서는 위에 적힌 시각의 값). 수익률은 모두 바이낸스 코인 가격 기준, 7vol은 __PERIOD__ 하루 평균 거래대금입니다. <b class="wn">!</b> = 주식분할 등으로 가격이 끊겨 맞지 않는 수익률.</div></div>
<div class="chart-grid" id="grid" hidden></div>
<script>
__CORE__
// 순위는 주말에 한 번 바뀐다. 9일이 넘으면 지난 데이터로 표시
if(Date.now()-Date.parse('__RANKED__'.replace(' ','T')+':00+09:00')>9*864e5)document.getElementById('upd').insertAdjacentHTML('beforeend',' <span class="old">⚠ 지난 순위 (주말 마스터 실행 필요)</span>');
// ── 당일 등락률 ── 바이낸스 일봉(09:00 KST 시작)을 직접 받아 1분마다 갱신. 못 받은 칸은 먼저 있던 값을 둔다
async function day1(){
  if(document.hidden)return;
  const ok=await Promise.all([...document.querySelectorAll('td.d1')].map(async td=>{
    try{
      const r=await fetch('https://fapi.binance.com/fapi/v1/klines?interval=1d&limit=1&symbol='+encodeURIComponent(td.dataset.sym));
      if(!r.ok)return false;
      const k=(await r.json())[0],v=(k[4]/k[1]-1)*100;
      if(!isFinite(v))return false;
      td.textContent=(v<0?'':'+')+v.toFixed(1)+'%';td.className='d1 '+(v>0?'up':v<0?'dn':'');return true;
    }catch(e){return false;}}));
  if(ok.length&&ok.every(Boolean))document.getElementById('d1t').textContent=new Date().toLocaleTimeString('ko-KR',{hour:'2-digit',minute:'2-digit',hour12:false,timeZone:'Asia/Seoul'});
}
day1();setInterval(day1,60000);document.addEventListener('visibilitychange',day1);
</script>
__POPUP__
<script>
// ── 차트 표시 ── 표의 순서대로 4열. 다시 누르면 보던 표로 돌아간다 (일봉 = 호버 차트에 실린 것)
let tblY=0;
function showCharts(on){
  if(on)tblY=scrollY;
  $('board').hidden=on;$('grid').hidden=!on;$('vw').textContent=on?'◀ 표':'📈 차트 표시';$('cnt').textContent='';
  if(!on){clear();done=true;scrollTo(0,tblY);return;}
  startGrid();
  const list=[...document.querySelectorAll('td.tk')];
  list.forEach((td,k)=>{
    const t=new Date();t.setMonth(t.getMonth()-2);const cut=t.toISOString().slice(0,10);      // 추세 배경은 TR차트처럼 최근 2개월만
    const d=(window.v4Daily[td.dataset.ticker.toUpperCase()]||[]).slice(-260).map(r=>r[0]<cut?r.slice(0,6):r);
    const [nm,what]=td.dataset.name.split(' · '),c=newCard(k,d,td.dataset.v4Market==='KR',
      '<span class="rk"></span><span class="tk"></span><span class="nm"></span>'+(what==='본주'?'':'<span class="bdg" title="본주가 없어 바이낸스 코인 차트">코인</span>'),d.length?d.at(-1)[0]:'');
    c.querySelector('.rk').textContent=td.previousElementSibling.textContent;
    c.querySelector('.tk').textContent=td.textContent.replace(/USDT$/,'');c.querySelector('.nm').textContent=nm;
    c.querySelector('.chart-title').title=td.textContent+' / '+td.dataset.name;});
  $('cnt').textContent=list.length+'종목';
  scrollTo(0,0);tick();
}
$('vw').onclick=()=>showCharts($('grid').hidden);
</script>
</body></html>
"""

if __name__ == "__main__":
    sys.exit(main())
