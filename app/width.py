"""시장 폭 탐색기 — 상승종목수 · 지수 이평 위/아래 · 이평선 위 종목수.

지수는 시총 가중이라 대형주 몇 개로도 올라간다. 이 프로그램은 **몇 종목이** 같이
가고 있는지를 종목 수 그대로 센다. 점수나 레짐 판정은 하지 않는다.

  1. 상승종목수      : 미국에 상장된 보통주 전체에서 그날 오른/내린 종목 수
  2. 지수 이평 위치  : 주요 지수가 9·21·50·120일선 위인지, 며칠째인지
  3. 이평선 위 종목수: S&P 500 · 나스닥에서 20·50·120일선 위에 있는 종목 수
  4. 52주 신고가/신저가 종목 수 (누적 A/D 선은 1번에서 화면이 만든다)

계산 함수는 전부 "날짜 × 티커 종가 표"만 받는 순수 함수라 네트워크 없이 테스트된다.
수집은 ``tools/width_us.py``(width.yml 워크플로)가 하고 ``data/width.json`` 에 쓴다.

숨겨 둔 '미장 마켓 브레스'(app/breadth.py)와 다른 점: 저쪽은 비율과 합성점수를
보고 모집단이 S&P 500 · 나스닥 100 이다. 여기는 모집단이 상장 종목 전체다.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, time, timezone
from pathlib import Path

DATA_FILE = os.environ.get("SUH_DH_WIDTH_FILE") or str(
    Path(__file__).resolve().parent.parent / "data" / "width.json"
)

# 저장 포맷 또는 모집단 정의가 바뀌면 올린다. 번호가 다르면 쌓아 둔 과거 값을
# 이어 붙이지 않는다 — 정의가 다른 숫자가 한 선에 섞이면 없던 계단이 생긴다.
SCHEMA = 1

COUNT_WINDOWS = (20, 50, 120)      # "N일선 위 종목 수"
INDEX_WINDOWS = (9, 21, 50, 120)   # 지수 이평
HIGH_LOW_WINDOW = 252              # 52주 ≈ 252거래일
STRIP_DAYS = 60                    # 지수 표의 위/아래 띠 길이

MAX_DAYS = 1260                    # 보관 거래일(약 5년)
# 최근 며칠은 매번 새로 계산하고, 그보다 오래된 날은 처음 센 값을 지킨다.
# 가격은 오늘 상장된 종목 것만 받을 수 있어서, 매번 전부 다시 세면 상장폐지된
# 종목이 과거에서도 사라진다(생존편향). 그날 센 값을 남겨 두면 앞으로 쌓이는
# 구간에는 이 편향이 없다.
REFRESH_DAYS = 10

# 하루이틀 빠진 종가는 직전 값으로 메운다. 안 메우면 결측 하루 때문에 그 종목의
# 120일선이 120일 동안 통째로 비어 버린다.
FILL_LIMIT = 5
# 종가가 같다고 볼 상대 오차. 분할 조정에서 생기는 부동소수 찌꺼기를 보합으로 본다.
FLAT_EPS = 1e-6

INDICES = (
    ("^GSPC", "S&P 500"),
    ("^IXIC", "나스닥 종합"),
    ("^NDX", "나스닥 100"),
    ("^DJI", "다우존스"),
    ("^RUT", "러셀 2000"),
    ("^SOX", "필라델피아 반도체"),
)

UNIVERSES = (
    ("all", "전체 상장"),
    ("spx", "S&P 500"),
    ("ndq", "나스닥 상장 전체"),
    ("ndx", "나스닥 100"),
)

FIELDS = (("adv", "dec", "unch", "nh", "nl")
          + tuple(f"a{w}" for w in COUNT_WINDOWS)     # N일선 위 종목 수
          + tuple(f"n{w}" for w in COUNT_WINDOWS))    # 그 분모(N일선이 있는 종목 수)


# ------------------------------------------------------------ 유니버스
# 나스닥 스크리너의 "stocks" 에는 보통주가 아닌 것도 섞여 있다. 우선주 · 채권형 ·
# 폐쇄형 펀드는 금리를 따라 움직여 상승종목수를 흐린다(NYSE 공식 A/D 의 오래된 문제).
_NOT_COMMON = re.compile(
    r"\bwarrants?\b|\brights\b|\bpreferred\b|\bpreference\b|\bnotes\b"
    r"|\bdebentures?\b|\bsubordinated\b|\d\s*%|\bfund\b|\betf\b|\betn\b"
    r"|\bmunicipal\b|\bmuni\w*", re.I)
_UNIT = re.compile(r"\bunits?\b", re.I)
_PARTNERSHIP_UNIT = re.compile(r"common units?|limited partner|depositary units?", re.I)
# 스팩은 10달러 근처에 붙어 있어 매일 보합·±0.1% 만 보탠다.
_NOT_COMMON_INDUSTRY = ("blank checks", "trusts except educational")


def yahoo_symbol(symbol: str) -> str:
    """나스닥 표기(BRK/B, CIG.C) → 야후 표기(BRK-B, CIG-C)."""
    return (symbol or "").strip().upper().replace("/", "-").replace(".", "-")


def is_common_stock(row: dict) -> bool:
    """나스닥 스크리너 원본 행이 보통주(ADR · 리츠 · MLP 포함)인가."""
    sym = (row.get("symbol") or "").strip().upper()
    if not sym or "^" in sym:                 # BAC^L = 우선주
        return False
    _, sep, cls = sym.partition("/")
    if sep and (len(cls) != 1 or cls in "UWR"):   # /WS 워런트 · /U 유닛 · /R 권리
        return False
    try:
        cap = float(str(row.get("marketCap") or 0).replace(",", "").replace("$", ""))
    except ValueError:
        cap = 0.0
    if cap <= 0:                              # 유닛 · 상장채권은 시총이 비어 있다
        return False
    name = row.get("name") or ""
    if _NOT_COMMON.search(name):
        return False
    if _UNIT.search(name) and not _PARTNERSHIP_UNIT.search(name):
        return False
    industry = (row.get("industry") or "").lower()
    return not any(industry.startswith(w) for w in _NOT_COMMON_INDUSTRY)


# -------------------------------------------------------------- 거래일
def finished_sessions(dates: list[str], now_et: datetime) -> list[str]:
    """장이 끝난 거래일만 남긴다.

    장중에 돌리면 야후가 '오늘' 행을 현재가로 채워 준다. 그걸 하루로 세면
    마감 뒤 값과 다른 숫자가 추이에 찍힌다.
    """
    if dates and dates[-1] == now_et.date().isoformat() and now_et.time() < time(16, 20):
        return dates[:-1]
    return dates


def drop_thin_tail(close, min_ratio: float = 0.9):
    """마지막 날 종가가 아직 덜 들어왔으면 그날을 뺀다.

    마감 직후에는 종목 일부만 새 종가를 받는다. 그대로 세면 상승종목수가
    실제보다 작게 찍히고, 추이에서는 폭락처럼 보인다.
    """
    counts = close.notna().sum(axis=1)
    while len(counts) > 1 and counts.iloc[-1] < counts.iloc[-2] * min_ratio:
        counts = counts.iloc[:-1]
    return close.loc[counts.index]


# ---------------------------------------------------------------- 계산
def _ints(values, valid) -> list:
    """정수 목록. 셀 수 있는 종목이 하나도 없던 날은 0 이 아니라 None 이다."""
    return [int(v) if ok else None for v, ok in zip(values, valid)]


def universe_series(close) -> dict[str, list]:
    """종가 표(날짜 × 티커) → 날짜별 종목 수. 키는 FIELDS."""
    filled = close.ffill(limit=FILL_LIMIT)
    has = close.notna()
    prev = filled.shift(1)

    traded = has & prev.notna()
    chg = (close / prev - 1).where(traded)
    total = traded.sum(axis=1)
    adv = (chg > FLAT_EPS).sum(axis=1)
    dec = (chg < -FLAT_EPS).sum(axis=1)
    ok = total > 0
    out = {"adv": _ints(adv, ok), "dec": _ints(dec, ok),
           "unch": _ints(total - adv - dec, ok)}

    for w in COUNT_WINDOWS:
        ma = filled.rolling(w).mean()
        valid = has & ma.notna()
        n = valid.sum(axis=1)
        out[f"a{w}"] = _ints(((close > ma) & valid).sum(axis=1), n > 0)
        out[f"n{w}"] = _ints(n, n > 0)

    # 종가 기준. 상장한 지 252거래일이 안 된 종목은 '52주'가 없으므로 세지 않는다.
    top = filled.rolling(HIGH_LOW_WINDOW).max()
    low = filled.rolling(HIGH_LOW_WINDOW).min()
    valid = has & top.notna()
    # 1년 내내 같은 값이면 최고가이자 최저가다. 신고가도 신저가도 아니다.
    valid &= top > low
    any_valid = (has & top.notna()).any(axis=1)
    out["nh"] = _ints(((close >= top) & valid).sum(axis=1), any_valid)
    out["nl"] = _ints(((close <= low) & valid).sum(axis=1), any_valid)
    return out


def moving_average(s, window: int, kind: str):
    if kind == "ema":
        return s.ewm(span=window, adjust=False, min_periods=window).mean()
    return s.rolling(window).mean()


def index_state(close) -> dict:
    """지수 하나의 현재가와 이평별 위/아래. ``close`` 는 결측 없는 종가 Series."""
    last, prev = float(close.iloc[-1]), float(close.iloc[-2])
    ma: dict[str, dict] = {}
    for kind in ("sma", "ema"):
        ma[kind] = {}
        for w in INDEX_WINDOWS:
            line = moving_average(close, w, kind)
            above = (close > line)[line.notna()]
            if above.empty:
                ma[kind][str(w)] = None
                continue
            now = bool(above.iloc[-1])
            streak = 0
            for v in reversed(above.tolist()):
                if bool(v) != now:
                    break
                streak += 1
            ma[kind][str(w)] = {
                "value": round(float(line.iloc[-1]), 2),
                "gap": round((last / float(line.iloc[-1]) - 1) * 100, 2),
                "above": now,
                "streak": streak,
                # 관측 전체가 한쪽이면 실제로는 더 길다 — 화면에서 "+" 를 붙인다.
                "streak_open": streak == len(above),
                "strip": "".join("1" if v else "0" for v in above.tail(STRIP_DAYS)),
            }
    return {"close": round(last, 2), "change": round((last / prev - 1) * 100, 2), "ma": ma}


def snapshot(closes: dict, index_close) -> dict:
    """유니버스별 종가 표와 지수 종가 표 → 저장할 내용(메타 제외).

    거래일은 S&P 500 지수가 있는 날로 정한다. 종목 수천 개를 합친 표에는 휴장일에
    몇 종목만 값이 찍힌 행이 끼어들 수 있어서다.
    """
    base = index_close["^GSPC"].dropna()
    dates = [str(d.date()) for d in base.index]
    universes = {}
    for key, label in UNIVERSES:
        table = closes[key].reindex(base.index)
        universes[key] = {"label": label, "size": int(table.shape[1]),
                          **universe_series(table)}

    indices = []
    for sym, label in INDICES:
        s = index_close[sym].reindex(base.index) if sym in index_close else None
        # 마지막 거래일 값이 없는 지수를 옛 값으로 보여 주면 "오늘 이평 위"가 거짓이 된다.
        if s is None or s.notna().sum() < 2 or s.isna().iloc[-1]:
            indices.append({"symbol": sym, "label": label, "state": None,
                            "close": [None] * len(dates)})
            continue
        indices.append({
            "symbol": sym, "label": label, "state": index_state(s.dropna()),
            "close": [None if v != v else round(float(v), 2) for v in s],
        })
    return {"schema": SCHEMA, "dates": dates, "asof": dates[-1],
            "universes": universes, "indices": indices}


def needs_backfill(old: dict | None) -> bool:
    """과거를 처음부터 길게 받아야 하나 — 쌓인 기간이 보관 기간보다 많이 짧을 때."""
    if not old or old.get("schema") != SCHEMA:
        return True
    return len(old.get("dates") or []) < MAX_DAYS * 0.95


def merge_history(old: dict | None, new: dict) -> dict:
    """예전에 센 값과 이번에 센 값을 이어 붙인다(REFRESH_DAYS 주석 참고).

    예전 값이 비어 있는 날(그때는 이평이나 52주 기록이 없던 구간)은 새로 센 값으로
    채운다. 결과는 최근 MAX_DAYS 거래일로 자른다.
    """
    if not old or old.get("schema") != new["schema"] or not old.get("dates"):
        old = {"dates": []}
    keep_before = new["dates"][-REFRESH_DAYS:][0]
    dates = sorted(set(old["dates"]) | set(new["dates"]))[-MAX_DAYS:]
    old_at = {d: i for i, d in enumerate(old["dates"])}
    new_at = {d: i for i, d in enumerate(new["dates"])}

    def pick(old_vals, new_vals):
        out = []
        for d in dates:
            o = old_vals[old_at[d]] if old_vals and d in old_at else None
            n = new_vals[new_at[d]] if d in new_at else None
            first, second = (o, n) if d < keep_before else (n, o)
            out.append(first if first is not None else second)
        return out

    merged = {**new, "dates": dates, "universes": {}, "indices": []}
    for key, uni in new["universes"].items():
        prev = (old.get("universes") or {}).get(key) or {}
        merged["universes"][key] = {
            **uni, **{f: pick(prev.get(f), uni[f]) for f in FIELDS}}
    prev_idx = {i["symbol"]: i for i in old.get("indices") or []}
    for idx in new["indices"]:
        merged["indices"].append(
            {**idx, "close": pick((prev_idx.get(idx["symbol"]) or {}).get("close"),
                                  idx["close"])})
    return merged


# ------------------------------------------------------------------ 뷰
def _demo() -> bool:
    return os.environ.get("SUH_DH_DEMO", "").strip() in ("1", "true", "yes")


def load(path: str | None = None) -> dict | None:
    """저장된 스냅샷. 없거나 깨졌으면 None."""
    try:
        data = json.loads(Path(path or DATA_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("dates") else None


def get_width() -> dict:
    """화면이 그대로 그리는 스냅샷."""
    data = load()
    if data is None and _demo():
        from .demo_data import demo_width

        data = demo_width()
    if data is None:
        return {"error": "아직 수집된 데이터가 없습니다. width 워크플로를 실행하세요."}
    return data


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
