#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
모닝 브리핑 — 매일 아침 코인·주식 시장을 자동으로 조사해 보고하는 프로그램.

동작 개요
  1) 무료 데이터 수집 (API 키 불필요)
     - 코인 시세/등락률/시가총액/BTC 도미넌스  (CoinGecko)
     - 공포·탐욕 지수                          (alternative.me)
     - 경제·코인 뉴스 헤드라인                  (RSS)
  2) 분석/요약
     - ANTHROPIC_API_KEY 가 있으면 Claude 가 데이터를 해석해
       '반등 시그널 / 주식 테마·관련주'까지 정리 (권장)
     - 키가 없으면 수집한 수치 + 헤드라인을 그대로 정리
  3) 출력/발송
     - briefings/YYYY-MM-DD.(txt|html) 로 저장
     - 텔레그램 / 이메일 설정이 있으면 자동 발송

설정은 환경변수 또는 같은 폴더의 .env 파일로 합니다. (.env.example 참고)

※ 본 프로그램의 출력은 정보 제공용이며 투자 자문이 아닙니다.
"""

import os
import sys
import html
import json
import smtplib
import datetime as dt
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

try:
    from zoneinfo import ZoneInfo
    KST = ZoneInfo("Asia/Seoul")
except Exception:
    KST = dt.timezone(dt.timedelta(hours=9))

import requests

try:
    import feedparser
except Exception:
    feedparser = None


# ----------------------------------------------------------------------------
# 설정
# ----------------------------------------------------------------------------

def load_dotenv(path=".env"):
    """python-dotenv 없이 .env 를 읽어 os.environ 에 채운다 (이미 있는 값은 유지)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)


def env(key, default=None):
    val = os.environ.get(key)
    return val if val not in (None, "") else default


# 추적할 코인 (CoinGecko id). 원하는 대로 바꿔도 됩니다.
COIN_IDS = ["bitcoin", "ethereum", "solana", "ripple", "binancecoin",
            "dogecoin", "cardano", "tron", "chainlink", "avalanche-2"]

# 뉴스 RSS 피드. URL 이 막히면 자동으로 건너뜁니다. 원하는 피드로 교체하세요.
NEWS_FEEDS = [
    ("경제", "https://www.yna.co.kr/rss/economy.xml"),          # 연합뉴스 경제
    ("증권", "https://www.yna.co.kr/rss/market.xml"),           # 연합뉴스 마켓
    ("코인", "https://www.coindesk.com/arc/outboundfeeds/rss/"),  # CoinDesk
]
HEADLINES_PER_FEED = 5

REQUEST_TIMEOUT = 15
USER_AGENT = "morning-briefing/1.0 (+https://github.com)"


# ----------------------------------------------------------------------------
# 데이터 수집
# ----------------------------------------------------------------------------

def _get(url, params=None):
    r = requests.get(url, params=params, timeout=REQUEST_TIMEOUT,
                     headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    r.raise_for_status()
    return r.json()


def fetch_crypto():
    """코인 시세/등락률 + 시장 전체 지표. 실패한 부분은 None 으로 남김."""
    out = {"coins": [], "global": None, "fng": None, "errors": []}

    # 1) 개별 코인 (KRW)
    try:
        data = _get(
            "https://api.coingecko.com/api/v3/coins/markets",
            params={
                "vs_currency": "krw",
                "ids": ",".join(COIN_IDS),
                "order": "market_cap_desc",
                "price_change_percentage": "24h,7d",
            },
        )
        for c in data:
            out["coins"].append({
                "name": c.get("name"),
                "symbol": (c.get("symbol") or "").upper(),
                "price": c.get("current_price"),
                "ch24": c.get("price_change_percentage_24h_in_currency"),
                "ch7d": c.get("price_change_percentage_7d_in_currency"),
            })
    except Exception as e:
        out["errors"].append(f"coingecko/markets: {e}")

    # 2) 시장 전체 (도미넌스/시총)
    try:
        g = _get("https://api.coingecko.com/api/v3/global").get("data", {})
        out["global"] = {
            "btc_dominance": (g.get("market_cap_percentage") or {}).get("btc"),
            "mcap_change_24h": g.get("market_cap_change_percentage_24h_usd"),
        }
    except Exception as e:
        out["errors"].append(f"coingecko/global: {e}")

    # 3) 공포·탐욕 지수
    try:
        f = _get("https://api.alternative.me/fng/", params={"limit": 1})
        item = (f.get("data") or [{}])[0]
        out["fng"] = {
            "value": int(item.get("value")) if item.get("value") else None,
            "label": item.get("value_classification"),
        }
    except Exception as e:
        out["errors"].append(f"alternative.me/fng: {e}")

    return out


def fetch_news():
    """RSS 헤드라인 수집. feedparser 없거나 피드가 막히면 빈 리스트."""
    sections = []
    if feedparser is None:
        return sections
    for label, url in NEWS_FEEDS:
        try:
            parsed = feedparser.parse(url, request_headers={"User-Agent": USER_AGENT})
            items = []
            for entry in parsed.entries[:HEADLINES_PER_FEED]:
                items.append({"title": entry.get("title", "").strip(),
                              "link": entry.get("link", "")})
            if items:
                sections.append({"label": label, "items": items})
        except Exception:
            continue
    return sections


# ----------------------------------------------------------------------------
# 신호 계산 (데이터 기반, 단순/중립)
# ----------------------------------------------------------------------------

def compute_signals(crypto):
    coins = [c for c in crypto["coins"] if c["ch24"] is not None]
    up24 = sum(1 for c in coins if c["ch24"] > 0)
    coins7 = [c for c in crypto["coins"] if c["ch7d"] is not None]
    up7 = sum(1 for c in coins7 if c["ch7d"] > 0)
    return {
        "tracked": len(crypto["coins"]),
        "up24": up24, "n24": len(coins),
        "up7": up7, "n7": len(coins7),
        "btc_dominance": (crypto["global"] or {}).get("btc_dominance"),
        "mcap_change_24h": (crypto["global"] or {}).get("mcap_change_24h"),
        "fng": crypto["fng"],
    }


# ----------------------------------------------------------------------------
# Claude 분석 (선택: API 키가 있을 때)
# ----------------------------------------------------------------------------

def synthesize_with_claude(crypto, signals, news, date_str):
    """반환: (브리핑_텍스트 또는 None, 시장일정_리스트). 키 없거나 실패 시 (None, [])."""
    api_key = env("ANTHROPIC_API_KEY")
    if not api_key:
        return None, []
    model = env("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    use_search = bool(env("USE_WEB_SEARCH"))

    # 수집한 사실 데이터를 프롬프트에 정리
    lines = [f"기준일: {date_str} (KST)", "", "[코인 데이터]"]
    for c in crypto["coins"]:
        if c["price"] is None:
            continue
        lines.append(
            f"- {c['name']}({c['symbol']}): "
            f"{c['price']:,.0f}원, 24h {fmt_pct(c['ch24'])}, 7d {fmt_pct(c['ch7d'])}"
        )
    g = crypto["global"] or {}
    if g.get("btc_dominance") is not None:
        lines.append(f"- BTC 도미넌스: {g['btc_dominance']:.1f}%")
    if g.get("mcap_change_24h") is not None:
        lines.append(f"- 전체 시총 24h 변화: {fmt_pct(g['mcap_change_24h'])}")
    if crypto.get("fng"):
        lines.append(f"- 공포·탐욕 지수: {crypto['fng'].get('value')} ({crypto['fng'].get('label')})")
    lines.append("")
    lines.append("[뉴스 헤드라인]")
    for sec in news:
        lines.append(f"<{sec['label']}>")
        for it in sec["items"]:
            lines.append(f"- {it['title']}")
    data_block = "\n".join(lines)

    prompt = f"""아래는 오늘 아침 자동 수집한 시장 데이터와 뉴스 헤드라인입니다.
이를 바탕으로 한국어 아침 브리핑을 작성하세요. 제공된 수치는 사실이니 그대로 활용하고,
헤드라인에 없는 구체적 수치는 지어내지 마세요.

{data_block}

다음 4개 섹션으로, 전체 350단어 이내로 간결하게 작성하세요. 이모지 헤더를 사용하세요:

🪙 코인 시장
- 위 데이터 기준 오늘 흐름 요약(2~3문장)
📈 반등 시그널
- 24h/7d 상승 종목 수, 도미넌스, 공포·탐욕 지수 등 데이터에 근거해 '반등 조짐'을 중립적으로 한두 줄. 단정/예측 금지.
🏷️ 주식·테마
- 헤드라인에서 읽히는 오늘의 주요 이슈와 테마. 관련 종목이 명확하면 1~3개 언급하되 불확실하면 언급하지 말 것.
📝 메모
- 오늘 챙길 포인트 한 줄

마지막 줄에 반드시: "※ 정보 제공용이며 투자 자문이 아닙니다."

그 다음 줄에 정확히 ===EVENTS=== 를 출력하고, 이어서 오늘부터 약 6주간의
한국·미국 증시·코인 중요 일정(FOMC, CPI 등 경제지표 발표, 주요 실적, 옵션 만기,
코인 반감기·토큰 언락 등)을 아래 JSON 배열로만 출력하세요. 설명·코드블록 없이 배열만.
[{{"date":"YYYY-MM-DD","title":"간결한 일정명","category":"crypto|stock|macro"}}]
확실한 날짜만, 최대 12개, 과거 날짜 제외. 없으면 [] 로."""

    body = {
        "model": model,
        "max_tokens": 1600,
        "messages": [{"role": "user", "content": prompt}],
    }
    if use_search:
        body["tools"] = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}]

    try:
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            data=json.dumps(body),
            timeout=90,
        )
        r.raise_for_status()
        blocks = r.json().get("content", [])
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        if not text:
            return None, []
        # 브리핑 본문과 시장일정(JSON) 분리
        events = []
        if "===EVENTS===" in text:
            text, _, ev_raw = text.partition("===EVENTS===")
            text = text.strip()
            events = _parse_events(ev_raw)
        return text, events
    except Exception as e:
        print(f"[warn] Claude 분석 실패, 데이터 모드로 진행: {e}", file=sys.stderr)
        return None, []


def _parse_events(raw):
    """Claude 응답에서 JSON 배열 부분만 안전하게 파싱."""
    try:
        s = raw.replace("```json", "").replace("```", "").strip()
        a, b = s.find("["), s.rfind("]")
        if a < 0 or b <= a:
            return []
        data = json.loads(s[a:b + 1])
        out = []
        for e in data:
            d = str(e.get("date", "")).strip()
            t = str(e.get("title", "")).strip()
            cat = e.get("category", "macro")
            if len(d) == 10 and d[4] == "-" and t:
                if cat not in ("crypto", "stock", "macro"):
                    cat = "macro"
                out.append({"date": d, "title": t[:60], "category": cat})
        return out[:14]
    except Exception:
        return []


# ----------------------------------------------------------------------------
# 포맷팅
# ----------------------------------------------------------------------------

def fmt_pct(v):
    if v is None:
        return "—"
    sign = "+" if v >= 0 else ""
    return f"{sign}{v:.1f}%"


def build_text(date_str, crypto, signals, news, ai_text):
    lines = [f"☀️ 모닝 브리핑 · {date_str} (KST)", "=" * 34, ""]

    if ai_text:
        lines.append(ai_text)
        lines.append("")
        lines.append("-" * 34)
        lines.append("📊 원자료")

    # 코인 표
    if crypto["coins"]:
        lines.append("")
        lines.append("🪙 주요 코인 (원화 / 24h / 7d)")
        for c in crypto["coins"]:
            if c["price"] is None:
                continue
            lines.append(f"  {c['symbol']:<5} {c['price']:>12,.0f}  "
                         f"{fmt_pct(c['ch24']):>7}  {fmt_pct(c['ch7d']):>7}")

    # 시장 신호
    s = signals
    sig = []
    if s["n24"]:
        sig.append(f"24h 상승 {s['up24']}/{s['n24']}")
    if s["n7"]:
        sig.append(f"7d 상승 {s['up7']}/{s['n7']}")
    if s["btc_dominance"] is not None:
        sig.append(f"BTC 도미넌스 {s['btc_dominance']:.1f}%")
    if s["mcap_change_24h"] is not None:
        sig.append(f"전체 시총 24h {fmt_pct(s['mcap_change_24h'])}")
    if s["fng"] and s["fng"].get("value") is not None:
        sig.append(f"공포·탐욕 {s['fng']['value']} ({s['fng']['label']})")
    if sig:
        lines.append("")
        lines.append("📈 시장 신호: " + " · ".join(sig))

    # 뉴스
    if news:
        lines.append("")
        lines.append("📰 뉴스 헤드라인")
        for sec in news:
            lines.append(f"  [{sec['label']}]")
            for it in sec["items"]:
                lines.append(f"   • {it['title']}")

    if not ai_text:
        lines.append("")
        lines.append("※ 정보 제공용이며 투자 자문이 아닙니다.")

    errs = crypto.get("errors")
    if errs:
        lines.append("")
        lines.append("(수집 실패: " + "; ".join(errs) + ")")

    return "\n".join(lines)


HEADER_EMOJIS = ("🪙", "📈", "🏷️", "📝", "📰", "☀️", "🔎", "💹")

PAGE_CSS = """<style>
  :root{font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Noto Sans KR',system-ui,sans-serif}
  *{box-sizing:border-box}
  body{margin:0;background:#EBEEF3;color:#141B26}
  .wrap{max-width:720px;margin:0 auto;padding:18px 14px 56px}
  .card{background:#fff;border:1px solid #E1E6EE;border-radius:18px;box-shadow:0 8px 28px rgba(20,27,38,.06);overflow:hidden}
  .bar{height:6px;background:linear-gradient(95deg,#FCD9A0,#F6B24A,#F2734E,#C95C8A)}
  .head{padding:18px 18px 14px}
  .head h1{margin:0;font-size:1.3rem;font-weight:800;letter-spacing:-.02em}
  .head .sub{font-size:.8rem;color:#5B6675;margin-top:5px}
  .sec{padding:2px 18px 16px}
  .sectitle{font-size:.72rem;font-weight:800;letter-spacing:.05em;color:#9AA4B2;margin:8px 0 10px}
  .ai .h{font-weight:800;font-size:1rem;margin:14px 0 6px}
  .ai .h:first-child{margin-top:2px}
  .ai .p{font-size:.93rem;line-height:1.62;color:#2a3240}
  .ai .note{color:#9AA4B2;font-size:.8rem;margin-top:12px}
  .ai .sp{height:6px}
  table.coins{width:100%;border-collapse:collapse;font-size:.9rem}
  table.coins th{text-align:left;font-size:.7rem;color:#9AA4B2;font-weight:700;padding:6px 4px;border-bottom:1px solid #E1E6EE}
  table.coins td{padding:8px 4px;border-bottom:1px solid #F2F4F8}
  table.coins .num{text-align:right;font-variant-numeric:tabular-nums;font-family:ui-monospace,'JetBrains Mono',monospace}
  table.coins .sym{font-weight:700}
  .up{color:#1F9D6B}.down{color:#D9485F}.muted{color:#9AA4B2}
  .chips{display:flex;flex-wrap:wrap;gap:7px;margin-top:12px}
  .chips span{font-size:.78rem;background:#F3F5F9;border:1px solid #E1E6EE;border-radius:8px;padding:4px 9px;color:#3a4150}
  .nb{margin-bottom:11px}
  .nb .nl{font-size:.74rem;font-weight:800;color:#3a4150;margin-bottom:4px}
  .nb ul{margin:0;padding-left:18px}
  .nb li{font-size:.86rem;line-height:1.5;margin-bottom:3px}
  .nb a{color:#2a3240;text-decoration:none}
  .nb a:active,.nb a:hover{text-decoration:underline}
  .disc{font-size:.72rem;color:#9AA4B2;padding:0 18px 18px;line-height:1.55}
  .divider{border-top:1px solid #EEF1F5;margin:0 18px 12px}
</style>"""


CALENDAR_STYLE = """<style>
  .cal-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:12px}
  .cal-month{font-size:1.05rem;font-weight:800}
  .cal-month .yr{font-size:.8rem;color:#5B6675;font-weight:600;margin-left:6px}
  .cal-nav{display:flex;gap:6px}
  .cal-nav button{height:32px;min-width:32px;padding:0;border-radius:9px;border:1px solid #E1E6EE;background:#fff;color:#5B6675;font-size:1rem;cursor:pointer}
  .cal-nav button:active{transform:translateY(1px)}
  .cal-dow{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:2px;margin-bottom:2px}
  .cal-dow span{font-size:.68rem;font-weight:700;color:#9AA4B2;text-align:center;padding:3px 0}
  .cal-dow .sun{color:#E07A8A}.cal-dow .sat{color:#7B91C9}
  .cal-cells{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:2px}
  .cal-cell{min-height:54px;min-width:0;overflow:hidden;border-radius:9px;padding:5px 4px;background:#F6F8FB;border:1px solid transparent;display:flex;flex-direction:column;gap:3px;cursor:pointer;text-align:left}
  .cal-cell.out{background:transparent}.cal-cell.out .d{opacity:.4}
  .cal-cell .d{font-size:.78rem;font-weight:700;color:#141B26}
  .cal-cell.sun .d{color:#E07A8A}.cal-cell.sat .d{color:#5E78BE}
  .cal-cell.today{background:#FFF1E1;border-color:#F4C58C}.cal-cell.today .d{color:#D9772A}
  .cal-cell.sel{outline:2px solid #EC8A3C;outline-offset:-2px}
  .cal-dots{display:flex;flex-wrap:wrap;gap:3px;margin-top:auto}
  .cal-dot{width:6px;height:6px;border-radius:50%}
  .cal-legend{display:flex;flex-wrap:wrap;gap:12px;margin-top:12px;padding-top:12px;border-top:1px solid #EEF1F5}
  .cal-legend i{display:inline-flex;align-items:center;gap:5px;font-size:.72rem;color:#5B6675;font-style:normal}
  .cal-legend i b{width:8px;height:8px;border-radius:50%}
  .cal-note{font-size:.7rem;color:#9AA4B2;margin-top:8px}
  .cal-scrim{position:fixed;inset:0;background:rgba(20,27,38,.42);display:none;align-items:flex-end;justify-content:center;z-index:50}
  .cal-scrim.on{display:flex}
  .cal-sheet{background:#fff;width:100%;max-width:460px;border-radius:18px 18px 0 0;max-height:86vh;overflow:auto;box-shadow:0 -10px 40px rgba(0,0,0,.18)}
  .cal-sh{display:flex;align-items:center;justify-content:space-between;padding:16px 18px 10px;position:sticky;top:0;background:#fff;border-bottom:1px solid #EEF1F5}
  .cal-sh .dd{font-size:1.02rem;font-weight:800}
  .cal-x{width:30px;height:30px;border-radius:8px;border:1px solid #E1E6EE;background:#fff;color:#5B6675;font-size:1rem;cursor:pointer}
  .cal-sbody{padding:12px 18px 22px}
  .cal-ev{display:flex;gap:10px;padding:9px 0;border-bottom:1px solid #F2F4F8;align-items:flex-start}
  .cal-ev .bar2{width:4px;align-self:stretch;border-radius:3px;min-height:26px;flex:0 0 auto}
  .cal-ev .ec{flex:1;min-width:0}
  .cal-ev .t{font-size:.88rem;font-weight:600}
  .cal-ev .m{font-size:.72rem;color:#5B6675;margin-top:2px;display:flex;gap:6px;flex-wrap:wrap;align-items:center}
  .cal-tag{font-size:.62rem;font-weight:700;padding:1px 6px;border-radius:5px;color:#fff}
  .cal-del{border:none;background:none;color:#9AA4B2;font-size:.74rem;font-weight:600;cursor:pointer}
  .cal-del:active{color:#D9485F}
  .cal-noev{color:#9AA4B2;font-size:.82rem;text-align:center;padding:12px 0}
  .cal-form{margin-top:14px;background:#F6F8FB;border:1px solid #E1E6EE;border-radius:12px;padding:13px}
  .cal-form .ft{font-size:.78rem;font-weight:800;margin-bottom:9px}
  .cal-field{margin-bottom:8px}
  .cal-field label{display:block;font-size:.7rem;font-weight:600;color:#5B6675;margin-bottom:3px}
  .cal-field input,.cal-field textarea{width:100%;border:1px solid #CDD4DF;border-radius:9px;padding:8px 10px;font-size:.86rem;font-family:inherit;background:#fff}
  .cal-field textarea{min-height:42px;resize:vertical}
  .cal-row{display:flex;gap:8px}.cal-row .cal-field{flex:1}
  .cal-cats{display:flex;gap:6px;flex-wrap:wrap}
  .cal-catb{border:1px solid #CDD4DF;background:#fff;border-radius:8px;padding:6px 10px;font-size:.76rem;font-weight:600;color:#5B6675;cursor:pointer;display:flex;align-items:center;gap:5px}
  .cal-catb b{width:8px;height:8px;border-radius:50%}
  .cal-catb.act{box-shadow:inset 0 0 0 1.5px #141B26;color:#141B26}
  .cal-save{width:100%;margin-top:4px;border:none;border-radius:10px;padding:11px;font-size:.88rem;font-weight:700;color:#fff;background:linear-gradient(120deg,#F6B24A,#F2734E);cursor:pointer}
</style>"""

CALENDAR_CARD = '''<div class="card"><div class="bar"></div>
<div class="sec" style="padding-top:16px">
  <div class="cal-head">
    <div class="cal-month"><span id="calM"></span><span class="yr" id="calY"></span></div>
    <div class="cal-nav"><button id="calPrev">&lsaquo;</button><button id="calToday" style="padding:0 10px;font-size:.78rem;font-weight:700">오늘</button><button id="calNext">&rsaquo;</button></div>
  </div>
  <div class="cal-dow"><span class="sun">일</span><span>월</span><span>화</span><span>수</span><span>목</span><span>금</span><span class="sat">토</span></div>
  <div class="cal-cells" id="calCells"></div>
  <div class="cal-legend"><i><b style="background:#E8973A"></b>내 일정</i><i><b style="background:#5B6BD2"></b>코인</i><i><b style="background:#1FA39B"></b>주식</i><i><b style="background:#D9485F"></b>경제</i></div>
  <div class="cal-note" id="calNote"></div>
</div></div>'''

CALENDAR_MODAL = '''<div class="cal-scrim" id="calScrim"><div class="cal-sheet">
  <div class="cal-sh"><div class="dd" id="calShDate"></div><button class="cal-x" id="calClose">&#10005;</button></div>
  <div class="cal-sbody">
    <div id="calEvs"></div>
    <div class="cal-form">
      <div class="ft">새 일정 추가</div>
      <div class="cal-field"><label>제목</label><input id="calT" maxlength="80" placeholder="예) 삼성전자 실적 확인"></div>
      <div class="cal-row">
        <div class="cal-field"><label>시간(선택)</label><input id="calTime" type="time"></div>
        <div class="cal-field"><label>분류</label>
          <div class="cal-cats" id="calCats">
            <button class="cal-catb act" data-c="personal"><b style="background:#E8973A"></b>내 일정</button>
            <button class="cal-catb" data-c="crypto"><b style="background:#5B6BD2"></b>코인</button>
            <button class="cal-catb" data-c="stock"><b style="background:#1FA39B"></b>주식</button>
            <button class="cal-catb" data-c="macro"><b style="background:#D9485F"></b>경제</button>
          </div>
        </div>
      </div>
      <div class="cal-field"><label>메모(선택)</label><textarea id="calNoteIn"></textarea></div>
      <button class="cal-save" id="calSave">일정 저장</button>
    </div>
  </div>
</div></div>'''

CALENDAR_JS = '''(function(){
  var CATS={personal:{l:'내 일정',c:'#E8973A'},crypto:{l:'코인',c:'#5B6BD2'},stock:{l:'주식',c:'#1FA39B'},macro:{l:'경제',c:'#D9485F'}};
  var MON=['1월','2월','3월','4월','5월','6월','7월','8월','9월','10월','11월','12월'];
  var WDF=['일요일','월요일','화요일','수요일','목요일','금요일','토요일'];
  var KEY='mb_events_v1';
  var market=(window.MB_MARKET||[]).filter(function(e){return e&&e.date&&e.title;}).map(function(e){
    return {date:e.date,title:e.title,category:(['crypto','stock','macro'].indexOf(e.category)>=0?e.category:'macro'),market:true};});
  var now=new Date();
  var st={vy:now.getFullYear(),vm:now.getMonth(),sel:null,personal:loadP(),cat:'personal'};
  function loadP(){try{var r=localStorage.getItem(KEY);return r?JSON.parse(r):[];}catch(e){return [];}}
  function saveP(){try{localStorage.setItem(KEY,JSON.stringify(st.personal));}catch(e){}}
  function pad(n){return (n<10?'0':'')+n;}
  function key(d){return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());}
  function todayKey(){return key(new Date());}
  function esc(s){return String(s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function evsOn(k){var a=[];st.personal.forEach(function(e){if(e.date===k)a.push(e);});market.forEach(function(e){if(e.date===k)a.push(e);});a.sort(function(x,y){return (x.time||'99').localeCompare(y.time||'99');});return a;}
  function renderCal(){
    document.getElementById('calM').textContent=MON[st.vm];
    document.getElementById('calY').textContent=st.vy+'년';
    var cells=document.getElementById('calCells');cells.innerHTML='';
    var first=new Date(st.vy,st.vm,1).getDay();
    var start=new Date(st.vy,st.vm,1-first);
    var tk=todayKey();
    for(var i=0;i<42;i++){
      var d=new Date(start.getFullYear(),start.getMonth(),start.getDate()+i);
      var k=key(d),out=d.getMonth()!==st.vm;
      var cell=document.createElement('div');
      cell.className='cal-cell'+(out?' out':'')+(d.getDay()===0?' sun':'')+(d.getDay()===6?' sat':'')+(k===tk?' today':'')+(k===st.sel?' sel':'');
      var h='<div class="d">'+d.getDate()+'</div>';
      var evs=evsOn(k);
      if(evs.length){var dots='<div class="cal-dots">';evs.slice(0,5).forEach(function(e){dots+='<span class="cal-dot" style="background:'+((CATS[e.category]||{}).c||'#999')+'"></span>';});h+=dots+'</div>';}
      cell.innerHTML=h;
      (function(kk){cell.addEventListener('click',function(){openDay(kk);});})(k);
      cells.appendChild(cell);
    }
    document.getElementById('calNote').textContent=market.length?'※ 시장 일정은 예상이며 변동될 수 있어요. 직접 확인하세요.':'';
  }
  function openDay(k){
    st.sel=k;var p=k.split('-');var d=new Date(+p[0],+p[1]-1,+p[2]);
    document.getElementById('calShDate').textContent=p[0]+'. '+p[1]+'. '+p[2]+' ('+WDF[d.getDay()]+')';
    renderEvs(k);
    document.getElementById('calT').value='';document.getElementById('calTime').value='';document.getElementById('calNoteIn').value='';
    setCat('personal');document.getElementById('calScrim').classList.add('on');renderCal();
  }
  function closeDay(){document.getElementById('calScrim').classList.remove('on');}
  function renderEvs(k){
    var box=document.getElementById('calEvs');var evs=evsOn(k);
    if(!evs.length){box.innerHTML='<div class="cal-noev">이 날의 일정이 없어요.</div>';return;}
    box.innerHTML='';
    evs.forEach(function(e){
      var c=CATS[e.category]||CATS.personal;var div=document.createElement('div');div.className='cal-ev';
      div.innerHTML='<div class="bar2" style="background:'+c.c+'"></div><div class="ec"><div class="t">'+esc(e.title)+'</div><div class="m"><span class="cal-tag" style="background:'+c.c+'">'+c.l+'</span>'+(e.time?'<span>'+e.time+'</span>':'')+(e.market?'<span style="color:#9AA4B2">예상</span>':'')+'</div>'+(e.note?'<div style="font-size:.8rem;color:#5B6675;margin-top:3px">'+esc(e.note)+'</div>':'')+'</div>'+(e.market?'':'<button class="cal-del" data-id="'+e.id+'">삭제</button>');
      box.appendChild(div);
    });
    box.querySelectorAll('.cal-del').forEach(function(btn){btn.addEventListener('click',function(){st.personal=st.personal.filter(function(x){return x.id!==btn.getAttribute('data-id');});saveP();renderEvs(k);renderCal();});});
  }
  function setCat(c){st.cat=c;document.querySelectorAll('#calCats .cal-catb').forEach(function(b){b.classList.toggle('act',b.getAttribute('data-c')===c);});}
  function save(){
    var t=document.getElementById('calT').value.trim();if(!t){document.getElementById('calT').focus();return;}
    st.personal.push({id:'e'+Date.now()+Math.random().toString(36).slice(2,6),date:st.sel,title:t,time:document.getElementById('calTime').value||'',note:document.getElementById('calNoteIn').value.trim(),category:st.cat});
    saveP();renderEvs(st.sel);renderCal();
    document.getElementById('calT').value='';document.getElementById('calTime').value='';document.getElementById('calNoteIn').value='';
  }
  document.getElementById('calPrev').addEventListener('click',function(){st.vm--;if(st.vm<0){st.vm=11;st.vy--;}renderCal();});
  document.getElementById('calNext').addEventListener('click',function(){st.vm++;if(st.vm>11){st.vm=0;st.vy++;}renderCal();});
  document.getElementById('calToday').addEventListener('click',function(){var n=new Date();st.vy=n.getFullYear();st.vm=n.getMonth();renderCal();});
  document.getElementById('calClose').addEventListener('click',closeDay);
  document.getElementById('calScrim').addEventListener('click',function(e){if(e.target.id==='calScrim')closeDay();});
  document.getElementById('calSave').addEventListener('click',save);
  document.querySelectorAll('#calCats .cal-catb').forEach(function(b){b.addEventListener('click',function(){setCat(b.getAttribute('data-c'));});});
  renderCal();
})();'''


def _ai_html(ai_text):
    if not ai_text:
        return ""
    out = []
    for line in ai_text.split("\n"):
        s = line.strip()
        if not s:
            out.append('<div class="sp"></div>')
        elif s.startswith("※"):
            out.append('<div class="note">' + html.escape(s) + '</div>')
        elif s.startswith(HEADER_EMOJIS):
            out.append('<div class="h">' + html.escape(s) + '</div>')
        else:
            out.append('<div class="p">' + html.escape(s) + '</div>')
    return '<div class="ai">' + "".join(out) + '</div>'


def build_html(date_str, updated_str, crypto, signals, news, ai_text, market_events=None):
    parts = ['<!doctype html><html lang="ko"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">',
             '<meta name="theme-color" content="#F2734E">',
             '<meta name="apple-mobile-web-app-capable" content="yes">',
             '<meta name="apple-mobile-web-app-title" content="모닝 브리핑">',
             '<title>모닝 브리핑 · ' + html.escape(date_str) + '</title>',
             PAGE_CSS, CALENDAR_STYLE,
             '</head><body><div class="wrap"><div class="card"><div class="bar"></div>',
             '<div class="head"><h1>☀️ 모닝 브리핑</h1><div class="sub">'
             + html.escape(date_str) + ' · 업데이트 ' + html.escape(updated_str) + '</div></div>']

    ai_block = _ai_html(ai_text)
    if ai_block:
        parts.append('<div class="sec">' + ai_block + '</div>')

    # 코인 표 + 신호 칩
    coin_rows = ""
    for c in crypto["coins"]:
        if c["price"] is None:
            continue

        def col(v):
            if v is None:
                return '<td class="num muted">—</td>'
            cls = "up" if v >= 0 else "down"
            return '<td class="num ' + cls + '">' + fmt_pct(v) + '</td>'

        coin_rows += ('<tr><td class="sym">' + html.escape(c["symbol"]) + '</td>'
                      + '<td class="num">' + format(c["price"], ",.0f") + '</td>'
                      + col(c["ch24"]) + col(c["ch7d"]) + '</tr>')

    s = signals
    chips = []
    if s["n24"]:
        chips.append('24h ↑ ' + str(s["up24"]) + '/' + str(s["n24"]))
    if s["n7"]:
        chips.append('7d ↑ ' + str(s["up7"]) + '/' + str(s["n7"]))
    if s["btc_dominance"] is not None:
        chips.append('BTC 도미넌스 ' + format(s["btc_dominance"], ".1f") + '%')
    if s["mcap_change_24h"] is not None:
        chips.append('시총 24h ' + fmt_pct(s["mcap_change_24h"]))
    if s["fng"] and s["fng"].get("value") is not None:
        chips.append('공포·탐욕 ' + str(s["fng"]["value"]) + ' (' + str(s["fng"].get("label")) + ')')
    chips_html = ('<div class="chips">'
                  + "".join('<span>' + html.escape(c) + '</span>' for c in chips)
                  + '</div>') if chips else ''

    if coin_rows or chips_html:
        if ai_block:
            parts.append('<div class="divider"></div>')
        block = '<div class="sec"><div class="sectitle">주요 코인 · 원화 / 24h / 7d</div>'
        if coin_rows:
            block += ('<table class="coins"><thead><tr><th>코인</th><th class="num">원화</th>'
                      '<th class="num">24h</th><th class="num">7d</th></tr></thead><tbody>'
                      + coin_rows + '</tbody></table>')
        block += chips_html + '</div>'
        parts.append(block)

    # 뉴스
    if news:
        nb = '<div class="sec"><div class="sectitle">뉴스 헤드라인</div>'
        for sec in news:
            items = ""
            for it in sec["items"]:
                t = html.escape(it["title"])
                if it["link"]:
                    items += ('<li><a href="' + html.escape(it["link"])
                              + '" target="_blank" rel="noopener">' + t + '</a></li>')
                else:
                    items += '<li>' + t + '</li>'
            nb += ('<div class="nb"><div class="nl">' + html.escape(sec["label"])
                   + '</div><ul>' + items + '</ul></div>')
        nb += '</div>'
        parts.append(nb)

    parts.append('<div class="disc">※ 정보 제공용이며 투자 자문이 아닙니다. 수치·뉴스는 직접 확인하세요.</div>')
    parts.append('</div>')  # close briefing card
    parts.append(CALENDAR_CARD)
    parts.append('</div>')  # close .wrap
    parts.append(CALENDAR_MODAL)
    parts.append('<script>window.MB_MARKET=' + json.dumps(market_events or [], ensure_ascii=False) + ';</script>')
    parts.append('<script>' + CALENDAR_JS + '</script>')
    parts.append('</body></html>')
    return "".join(parts)


# ----------------------------------------------------------------------------
# 발송
# ----------------------------------------------------------------------------

def send_telegram(text):
    token = env("TELEGRAM_BOT_TOKEN")
    chat_id = env("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return False
    try:
        # 텔레그램 메시지 4096자 제한 → 안전하게 자름
        payload = text if len(text) <= 3900 else text[:3900] + "\n…(생략)"
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat_id, "text": payload, "disable_web_page_preview": True},
            timeout=REQUEST_TIMEOUT,
        )
        r.raise_for_status()
        print("[ok] 텔레그램 발송 완료")
        return True
    except Exception as e:
        print(f"[warn] 텔레그램 발송 실패: {e}", file=sys.stderr)
        return False


def send_email(date_str, text, html_body):
    host = env("SMTP_HOST")
    user = env("SMTP_USER")
    pw = env("SMTP_PASS")
    to = env("EMAIL_TO", user)
    if not (host and user and pw and to):
        return False
    try:
        port = int(env("SMTP_PORT", "465"))
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"☀️ 모닝 브리핑 {date_str}"
        msg["From"] = user
        msg["To"] = to
        msg.attach(MIMEText(text, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pw)
            s.sendmail(user, [to], msg.as_string())
        print("[ok] 이메일 발송 완료")
        return True
    except Exception as e:
        print(f"[warn] 이메일 발송 실패: {e}", file=sys.stderr)
        return False


# ----------------------------------------------------------------------------
# 메인
# ----------------------------------------------------------------------------

def main():
    load_dotenv()
    today = dt.datetime.now(KST)
    date_str = today.strftime("%Y-%m-%d (%a)")
    file_date = today.strftime("%Y-%m-%d")

    print(f"모닝 브리핑 생성 중… {date_str}")
    crypto = fetch_crypto()
    news = fetch_news()
    signals = compute_signals(crypto)
    ai_text, market_events = synthesize_with_claude(crypto, signals, news, date_str)

    text = build_text(date_str, crypto, signals, news, ai_text)
    updated_str = today.strftime("%H:%M")
    html_body = build_html(date_str, updated_str, crypto, signals, news, ai_text, market_events)

    site_dir = env("SITE_DIR", "site")
    os.makedirs(site_dir, exist_ok=True)
    index_path = os.path.join(site_dir, "index.html")     # 항상 '최신' = 홈화면에서 여는 페이지
    dated_path = os.path.join(site_dir, f"{file_date}.html")
    txt_path = os.path.join(site_dir, f"{file_date}.txt")
    for p in (index_path, dated_path):
        with open(p, "w", encoding="utf-8") as f:
            f.write(html_body)
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(text)

    print("\n" + text + "\n")
    print(f"[ok] 페이지 저장: {index_path} (+ {dated_path})")

    send_telegram(text)
    send_email(date_str, text, html_body)


if __name__ == "__main__":
    main()
