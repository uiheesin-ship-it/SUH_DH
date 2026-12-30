#!/usr/bin/env python3
"""시장 폭 탐색기 수집기 → data/width.json.

흐름:
  1. 유니버스 : 나스닥 스크리너(전체 상장) 원본에서 보통주만 남긴다. 거래소 구분은
                빌드가 커밋해 두는 data/us_exchanges.json, S&P 500 은 공개 CSV,
                나스닥 100 은 나스닥이 내는 구성종목 목록을 쓴다.
                원천이 막히면 지난번 목록(data/width_universe.json)을 재사용한다.
  2. 가격     : 평소 2년치, 과거를 채울 때는 10년치 종가를 배치로 받는다(correl 수집기의 재시도 로직 재사용).
                배당은 되돌리지 않고 분할만 조정한 종가 — 차트에서 보는 이평과 같다.
  3. 계산     : app/width.py 의 순수 함수.
  4. 저장     : 예전에 센 값은 지키고 최근 10거래일만 새로 센다.

수신이 덜 됐으면 덮어쓰지 않고 **실패로** 끝낸다. 종목이 빠진 채로 세면
상승종목수가 줄어든 것처럼 보이는 거짓 신호가 남는다.

  python tools/width_us.py            # 새 거래일이 있을 때만 수집
  python tools/width_us.py --force    # 이미 최신이어도 다시 계산
  python tools/width_us.py --rebuild  # 쌓아 둔 과거 값을 버리고 처음부터

샌드박스에서는 Yahoo·Nasdaq 이 막히므로 GitHub Actions 에서 실행한다.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import nasdaq_universe, width  # noqa: E402
from tools.breadth_us import NDX_100, spx_constituents  # noqa: E402
from tools.correl_us import Bail, download, log, missing_anchors  # noqa: E402

OUT = ROOT / "data" / "width.json"
UNIVERSE_CACHE = ROOT / "data" / "width_universe.json"
EXCHANGES = ROOT / "data" / "us_exchanges.json"

PERIOD = "2y"                      # 평소: 최근 10거래일을 다시 세는 데 필요한 만큼(52주 + 여유)
# 과거를 채울 때. 보관은 5년이지만, 맨 앞 날짜부터 120일선과 52주 신고가가 있으려면
# 그보다 앞선 가격이 필요하다(야후 기간 옵션은 5y 다음이 10y 다).
BACKFILL_PERIOD = "10y"
# 목록이 이보다 짧으면 원천이 막혔거나 잘린 것이다. 정상값은 전체 5천여 ·
# 나스닥 3천여 · S&P 500 503 · 나스닥 100 101 안팎.
MIN_SIZE = {"all": 3500, "spx": 480, "ndq": 1800, "ndx": 95}
MIN_RECEIVED = 0.95                # 유니버스마다 이 비율은 가격이 들어와야 한다
MAX_MISSING_ANCHORS = 2


# ------------------------------------------------------------ 1. 유니버스
def live_lists() -> dict[str, list[str]]:
    """지금 원천에서 받은 유니버스별 야후 심볼. 못 받은 것은 빈 목록."""
    rows, err = nasdaq_universe.fetch_rows("stocks")
    common = {width.yahoo_symbol(r["symbol"]) for r in rows if width.is_common_stock(r)}
    log(f"  나스닥 스크리너 {len(rows)}행{f' (오류 {err})' if err else ''} "
        f"→ 보통주 {len(common)}종목")

    try:
        exchange = json.loads(EXCHANGES.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        log(f"  거래소 목록을 못 읽었습니다: {e}")
        exchange = {}
    on_nasdaq = {width.yahoo_symbol(s) for s, ex in exchange.items() if ex == "NASDAQ"}

    spx = {width.yahoo_symbol(s) for s in spx_constituents()}
    ndx = {width.yahoo_symbol(s) for s in nasdaq_universe.fetch_nasdaq100()}
    return {
        "all": sorted(common | spx | ndx) if common else [],
        "spx": sorted(spx),
        "ndq": sorted(common & on_nasdaq | ndx) if common and on_nasdaq else [],
        "ndx": sorted(ndx),
    }


def universe_lists() -> dict[str, list[str]]:
    """유니버스 네 개. 원천이 막힌 것만 지난번 목록으로 바꾼다."""
    try:
        cached = json.loads(UNIVERSE_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cached = {}
    lists = live_lists()
    for key, floor in MIN_SIZE.items():
        if len(lists[key]) >= floor:
            continue
        if len(cached.get(key) or []) >= floor:
            log(f"  {key}: 새 목록이 {len(lists[key])}종목뿐이라 지난번 목록"
                f"({len(cached[key])}종목)을 재사용합니다")
            lists[key] = cached[key]
        elif key == "ndx":
            log(f"  ndx: 목록도 캐시도 없어 저장소에 적어 둔 {len(NDX_100)}종목을 씁니다")
            lists[key] = sorted(NDX_100)
        else:
            raise Bail(f"{key} 유니버스를 얻지 못했습니다"
                       f"({len(lists[key])}종목 < {floor}, 재사용할 목록도 없음).")
    log("  유니버스: " + ", ".join(f"{k} {len(v)}" for k, v in lists.items()))
    return lists


# ---------------------------------------------------------------- 2. 가격
def index_closes(now_et: datetime, period: str):
    """지수 종가 표. S&P 500 이 없으면 거래일을 정할 수 없어 중단한다."""
    close, _ = download([s for s, _ in width.INDICES], period, auto_adjust=False)
    if close is None or "^GSPC" not in close.columns:
        raise Bail("S&P 500 지수를 못 받아 거래일을 정할 수 없습니다.")
    close = close.loc[close["^GSPC"].notna()]
    dates = [str(d.date()) for d in close.index]
    return close.iloc[:len(width.finished_sessions(dates, now_et))]


def check_received(close, lists: dict[str, list[str]]) -> None:
    gone = missing_anchors(close)
    if len(gone) > MAX_MISSING_ANCHORS:
        raise Bail(f"대형주 {len(gone)}개를 못 받았습니다({', '.join(gone)}).")
    for key, syms in lists.items():
        got = sum(1 for s in syms if s in close.columns)
        log(f"  {key}: {got}/{len(syms)}종목 수신")
        if got < len(syms) * MIN_RECEIVED:
            raise Bail(f"{key} 가격이 {got}/{len(syms)}종목만 들어왔습니다 — "
                       f"기존 데이터를 그대로 둡니다.")


# ------------------------------------------------------------------ main
def main() -> None:
    rebuild = "--rebuild" in sys.argv[1:]
    force = rebuild or "--force" in sys.argv[1:]
    now_et = datetime.now(ZoneInfo("America/New_York"))
    old = None if rebuild else width.load(str(OUT))

    backfill = width.needs_backfill(old)
    period = BACKFILL_PERIOD if backfill else PERIOD

    log(f"지수 받는 중 ({period}) ...")
    idx = index_closes(now_et, period)
    session = str(idx.index[-1].date())
    log(f"  마지막 마감 거래일 {session}")
    if not backfill and not force and old["asof"] >= session:
        log("이미 최신입니다. 수집하지 않습니다.")
        return

    log("유니버스 구성 중 ...")
    lists = universe_lists()
    symbols = sorted(set().union(*lists.values()) | {"SPY"})   # SPY 는 수신 점검용

    log(f"가격 받는 중 ({len(symbols)}종목, {period}) ...")
    close, _ = download(symbols, period, auto_adjust=False)
    if close is None or close.empty:
        raise Bail("가격을 하나도 받지 못했습니다.")
    check_received(close, lists)

    close = width.drop_thin_tail(close.reindex(idx.index))
    if len(close) < len(idx):
        log(f"  종가가 덜 들어온 {len(idx) - len(close)}일을 뺍니다 "
            f"(기준일 {close.index[-1].date()})")
        idx = idx.loc[close.index]

    log("계산 중 ...")
    tables = {k: close[[s for s in syms if s in close.columns]]
              for k, syms in lists.items()}
    data = width.merge_history(old, width.snapshot(tables, idx))
    data["updated"] = width.utcnow()
    data["demo"] = False

    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                   encoding="utf-8")
    UNIVERSE_CACHE.write_text(json.dumps(lists, separators=(",", ":")), encoding="utf-8")

    log(f"Wrote {OUT} — {len(data['dates'])}일, {OUT.stat().st_size / 1e3:.0f}KB, "
        f"기준일 {data['asof']}")
    for key, uni in data["universes"].items():
        log(f"  {uni['label']:<10} " + " ".join(f"{f}={uni[f][-1]}" for f in width.FIELDS))
    for i in data["indices"]:
        st = i["state"]
        log(f"  {i['label']:<10} " + ("값 없음" if not st else f"{st['close']} " + " ".join(
            f"{w}일 {'위' if m['above'] else '아래'}({m['gap']:+.1f}%, {m['streak']}일)"
            for w, m in st["ma"]["sma"].items() if m)))


if __name__ == "__main__":
    try:
        main()
    except Bail as e:
        log(f"중단: {e}")
        sys.exit(1)
