"""시장 폭 탐색기: 종목 수 세기 · 지수 이평 위치 · 과거 값 보존 · 수신 불량 차단.

시장 값 자체는 검증할 수 없으므로, 답을 손으로 셀 수 있는 작은 가격표로
세는 규칙을 고정한다.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app import width
from tools import width_us
from tools.correl_us import ANCHORS

ROOT = Path(__file__).resolve().parent.parent


def table(cols: dict, end="2026-12-24"):
    n = len(next(iter(cols.values())))
    return pd.DataFrame(cols, index=pd.bdate_range(end=end, periods=n), dtype=float)


# ------------------------------------------------------------ 종목 수 세기
def test_advancers_decliners_unchanged():
    s = width.universe_series(table({
        "UP": [10, 11, 12], "DOWN": [10, 9, 8], "FLAT": [10, 10, 10], "TURN": [10, 11, 10]}))
    assert s["adv"] == [None, 2, 1]        # 첫날은 전일이 없어 셀 수 없다(0 이 아니다)
    assert s["dec"] == [None, 1, 2]
    assert s["unch"] == [None, 1, 1]


def test_a_stock_with_no_price_today_is_not_counted():
    """거래정지·상장 전 종목은 상승·하락·보합 어디에도 안 들어간다."""
    s = width.universe_series(table({
        "A": [10, 11, 12], "HALT": [10, 11, np.nan], "NEW": [np.nan, np.nan, 5]}))
    assert (s["adv"][-1], s["dec"][-1], s["unch"][-1]) == (1, 0, 0)


def test_one_missing_day_compares_with_the_last_known_close():
    s = width.universe_series(table({"A": [10, np.nan, 9], "B": [10, 10, 10]}))
    assert s["dec"][-1] == 1


def test_split_rounding_noise_is_unchanged():
    s = width.universe_series(table({"A": [10.0, 10.0 * (1 + 1e-9)]}))
    assert (s["adv"][-1], s["unch"][-1]) == (0, 1)


def test_count_above_moving_average_has_its_own_denominator():
    """상장한 지 얼마 안 된 종목은 그 이평이 없으므로 분모에서도 빠진다."""
    n = 60
    s = width.universe_series(table({
        "UP": list(np.linspace(10, 20, n)),
        "DOWN": list(np.linspace(20, 10, n)),
        "IPO": [np.nan] * 30 + list(np.linspace(10, 20, 30)),
    }))
    assert (s["a20"][-1], s["n20"][-1]) == (2, 3)
    assert (s["a50"][-1], s["n50"][-1]) == (1, 2)     # IPO 는 50일이 안 됐다
    assert (s["a120"][-1], s["n120"][-1]) == (None, None)


def test_a_single_hole_does_not_erase_the_moving_average():
    up = list(np.linspace(10, 20, 60))
    up[45] = np.nan
    s = width.universe_series(table({"A": up}))
    assert (s["a50"][-1], s["n50"][-1]) == (1, 1)


def test_new_highs_and_lows_need_a_full_year():
    n = 260
    s = width.universe_series(table({
        "UP": list(np.linspace(10, 20, n)), "DOWN": list(np.linspace(20, 10, n)),
        "FLAT": [10.0] * n, "YOUNG": [np.nan] * 100 + list(np.linspace(10, 20, n - 100)),
    }))
    assert s["nh"][width.HIGH_LOW_WINDOW - 2] is None
    assert (s["nh"][-1], s["nl"][-1]) == (1, 1)       # FLAT · YOUNG 은 세지 않는다


# ------------------------------------------------------------- 지수 이평
def test_index_state_side_gap_and_streak():
    closes = [100.0] * 130 + [90.0] * 3 + [110.0] * 2
    st = width.index_state(table({"X": closes})["X"])
    assert st["change"] == 0
    for kind in ("sma", "ema"):
        assert set(st["ma"][kind]) == {"9", "21", "50", "120"}
    m = st["ma"]["sma"]["9"]
    # 최근 9일 = 100×4, 90×3, 110×2 → 평균 98.89
    assert m["value"] == 98.89 and m["above"] is True
    assert m["gap"] == round((110 / (890 / 9) - 1) * 100, 2)
    assert m["streak"] == 2 and m["strip"].endswith("00011")
    assert len(m["strip"]) == width.STRIP_DAYS


def test_index_exactly_on_its_average_is_not_above():
    st = width.index_state(table({"X": [100.0] * 130})["X"])
    assert st["ma"]["sma"]["50"]["above"] is False


def test_index_state_too_short_for_the_long_average():
    st = width.index_state(table({"X": list(range(1, 61))})["X"])
    assert st["ma"]["sma"]["120"] is None and st["ma"]["ema"]["120"] is None
    assert st["ma"]["sma"]["50"]["streak_open"] is True


# ------------------------------------------------------------ 유니버스
@pytest.mark.parametrize("symbol,name,extra,keep", [
    ("AAPL", "Apple Inc. Common Stock", {}, True),
    ("BRK/B", "Berkshire Hathaway Inc.", {}, True),
    ("TSM", "Taiwan Semiconductor Manufacturing Company Ltd.", {}, True),
    ("AMX", "America Movil ADS (each representing the right to receive twenty (20) Series B Shares",
     {}, True),
    ("ET", "Energy Transfer LP Common Units", {}, True),
    ("UPS", "United Parcel Service Inc. Common Stock", {}, True),
    ("BAC^L", "Bank of America Corporation Preferred", {}, False),
    ("ABC/WS", "Some Corp Warrants", {}, False),
    ("ABC/U", "Some Acquisition Corp Units", {}, False),
    ("ABCDU", "Some Acquisition Corp. Units", {}, False),
    ("TBB", "AT&T Inc. 5.350% Global Notes due 2066", {}, False),
    ("PDI", "PIMCO Dynamic Income Fund Common Stock", {}, False),
    ("GENVR", "Gen Digital Inc. Contingent Value Rights", {}, False),
    ("TACO", "Berto Acquisition Corp. Ordinary Shares", {"industry": "Blank Checks"}, False),
    ("NOCAP", "No Market Cap Inc. Common Stock", {"marketCap": "0.00"}, False),
])
def test_common_stock_filter(symbol, name, extra, keep):
    row = {"symbol": symbol, "name": name, "marketCap": "1000000000.00", "industry": "X", **extra}
    assert width.is_common_stock(row) is keep


def test_yahoo_symbol():
    assert width.yahoo_symbol("BRK/B") == "BRK-B"
    assert width.yahoo_symbol("cig.c") == "CIG-C"


# -------------------------------------------------------------- 거래일
def test_todays_unfinished_session_is_dropped():
    dates = ["2026-12-23", "2026-12-24"]
    assert width.finished_sessions(dates, datetime(2026, 12, 24, 11, 0)) == dates[:1]
    assert width.finished_sessions(dates, datetime(2026, 12, 24, 17, 0)) == dates
    assert width.finished_sessions(dates, datetime(2026, 12, 25, 9, 0)) == dates


def test_a_half_filled_last_day_is_dropped():
    t = table({f"T{i}": [10.0, 11.0, 12.0] for i in range(20)})
    t.iloc[-1, 5:] = np.nan
    assert len(width.drop_thin_tail(t)) == 2
    assert len(width.drop_thin_tail(t.iloc[:2])) == 2


# ---------------------------------------------------- 스냅샷 · 과거 보존
def market(n=300, tickers=40, end="2026-12-24", seed=1):
    rng = np.random.default_rng(seed)
    walk = 50 * np.exp(np.cumsum(rng.normal(0, .02, (n, tickers)), axis=0))
    close = table({f"T{i}": walk[:, i] for i in range(tickers)}, end)
    idx = table({s: walk[:, k] * 100 for k, (s, _) in enumerate(width.INDICES)}, end)
    return {k: close for k, _ in width.UNIVERSES}, idx


def test_snapshot_shape_is_json_and_aligned():
    closes, idx = market()
    snap = json.loads(json.dumps(width.snapshot(closes, idx)))
    n = len(snap["dates"])
    assert snap["asof"] == snap["dates"][-1] == "2026-12-24"
    for uni in snap["universes"].values():
        for f in width.FIELDS:
            assert len(uni[f]) == n, f
        assert uni["adv"][-1] + uni["dec"][-1] + uni["unch"][-1] == uni["size"] == 40
    assert [i["label"] for i in snap["indices"]] == [lab for _, lab in width.INDICES]


def test_snapshot_marks_an_index_without_todays_close():
    """어제 값으로 '오늘 이평 위'라고 말하지 않는다."""
    closes, idx = market()
    idx.loc[idx.index[-1], "^SOX"] = np.nan
    snap = width.snapshot(closes, idx.drop(columns="^RUT"))
    state = {i["symbol"]: i["state"] for i in snap["indices"]}
    assert state["^SOX"] is None and state["^RUT"] is None and state["^GSPC"]


def test_history_keeps_what_was_counted_then():
    closes, idx = market()
    new = width.snapshot(closes, idx)
    old = json.loads(json.dumps(new))
    old["dates"] = ["2020-01-02"] + old["dates"][1:]      # 새 수집에는 없는 옛 거래일
    old["universes"]["all"]["adv"] = [7] * len(old["dates"])
    out = width.merge_history(old, new)

    adv = dict(zip(out["dates"], out["universes"]["all"]["adv"]))
    assert adv["2020-01-02"] == 7
    assert adv[new["dates"][-width.REFRESH_DAYS - 1]] == 7          # 오래된 날은 그대로
    fresh = dict(zip(new["dates"], new["universes"]["all"]["adv"]))
    for d in new["dates"][-width.REFRESH_DAYS:]:
        assert adv[d] == fresh[d]                                   # 최근은 새로 센 값
    assert all(len(u[f]) == len(out["dates"])
               for u in out["universes"].values() for f in width.FIELDS)


def test_history_is_dropped_when_the_definition_changes():
    closes, idx = market()
    new = width.snapshot(closes, idx)
    old = {**json.loads(json.dumps(new)), "schema": -1}
    old["universes"]["all"]["adv"] = [7] * len(old["dates"])
    assert width.merge_history(old, new)["universes"] == new["universes"]
    assert width.merge_history(None, new)["universes"] == new["universes"]


def test_history_is_capped():
    closes, idx = market()
    new = width.snapshot(closes, idx)
    days = [str(d.date()) for d in pd.bdate_range(end="2015-01-01", periods=width.MAX_DAYS + 50)]
    old = {**new, "dates": days, "indices": [], "universes": {}}
    out = width.merge_history(old, new)
    assert len(out["dates"]) == len(out["indices"][0]["close"]) == width.MAX_DAYS
    assert out["dates"][-1] == new["dates"][-1]


def test_backfill_fills_gaps_but_keeps_counted_days():
    closes, idx = market()
    new = width.snapshot(closes, idx)
    at = len(new["dates"]) - 100
    old = json.loads(json.dumps(new))                    # 짧게 받아 앞쪽 이평이 비어 있던 예전 값
    old["dates"] = old["dates"][at:]
    for u in old["universes"].values():
        for f in width.FIELDS:
            u[f] = [None if i < 30 and f == "a50" else 7 for i in range(100)]
    out = width.merge_history(old, new)["universes"]["all"]
    fresh = new["universes"]["all"]
    assert out["a50"][at] == fresh["a50"][at]            # 비어 있던 날은 새 값으로
    assert out["a50"][at + 40] == 7                      # 이미 센 날은 그대로
    assert out["adv"][at] == 7 and out["adv"][at - 1] == fresh["adv"][at - 1]


def test_long_history_is_fetched_only_until_it_is_filled():
    def saved(n, schema=width.SCHEMA):
        return {"schema": schema, "dates": ["d"] * n}
    assert width.needs_backfill(None)
    assert width.needs_backfill(saved(504))
    assert width.needs_backfill(saved(width.MAX_DAYS, schema=-1))
    assert not width.needs_backfill(saved(width.MAX_DAYS))


# ------------------------------------------- 수집기: 불량 수신은 저장하지 않는다
@pytest.fixture
def collector(monkeypatch, tmp_path):
    """네트워크 자리에 합성 시장을 꽂은 수집기."""
    lists = {"all": [f"T{i}" for i in range(4000)] + ANCHORS, "spx": [f"T{i}" for i in range(500)],
             "ndq": [f"T{i}" for i in range(2500)], "ndx": [f"T{i}" for i in range(100)]}
    n = 30
    days = pd.bdate_range(end="2026-12-24", periods=n)
    walk = 50 + np.cumsum(np.random.default_rng(0).normal(0, .5, (n, 4000)), axis=0)
    prices = pd.DataFrame(walk, index=days, columns=[f"T{i}" for i in range(4000)])
    prices = prices.assign(**{a: 100.0 for a in ANCHORS})
    idx = pd.DataFrame({s: np.linspace(100, 120, n) for s, _ in width.INDICES}, index=days)
    env = {"lists": lists, "prices": prices, "calls": [], "periods": []}

    def download(symbols, period, auto_adjust=True):
        assert auto_adjust is False
        env["calls"].append(len(symbols))
        env["periods"].append(period)
        src = idx if symbols[0].startswith("^") else env["prices"]
        return src[[s for s in symbols if s in src.columns]], None

    monkeypatch.setattr(width_us, "download", download)
    monkeypatch.setattr(width_us, "live_lists", lambda: {k: list(v) for k, v in env["lists"].items()})
    monkeypatch.setattr(width_us, "OUT", tmp_path / "width.json")
    monkeypatch.setattr(width_us, "UNIVERSE_CACHE", tmp_path / "width_universe.json")
    monkeypatch.setattr(width_us.sys, "argv", ["width_us.py"])
    env["out"] = tmp_path / "width.json"
    return env


def test_collector_writes_then_skips_when_fresh(collector, monkeypatch):
    monkeypatch.setattr(width, "MAX_DAYS", 30)            # 과거가 다 채워진 상태
    width_us.main()
    data = json.loads(collector["out"].read_text(encoding="utf-8"))
    assert data["asof"] == "2026-12-24" and data["universes"]["spx"]["size"] == 500
    collector["calls"].clear()
    width_us.main()
    assert collector["calls"] == [len(width.INDICES)]     # 지수만 확인하고 끝난다
    assert collector["periods"] == [width_us.BACKFILL_PERIOD] * 2 + [width_us.PERIOD]


def test_collector_backfills_even_when_the_last_day_is_fresh(collector):
    width_us.main()                                       # 30일뿐이라 5년에 못 미친다
    collector["calls"].clear()
    collector["periods"].clear()
    width_us.main()
    assert len(collector["calls"]) == 2
    assert set(collector["periods"]) == {width_us.BACKFILL_PERIOD}


def test_collector_refuses_a_partial_download(collector):
    collector["out"].write_text("{}", encoding="utf-8")
    collector["prices"] = collector["prices"].drop(columns=[f"T{i}" for i in range(100, 200)])
    with pytest.raises(width_us.Bail, match="spx"):
        width_us.main()
    assert collector["out"].read_text(encoding="utf-8") == "{}"


def test_collector_reuses_the_last_list_when_a_source_is_blocked(collector):
    width_us.main()
    collector["lists"] = {**collector["lists"], "all": [], "ndq": []}
    width_us.sys.argv.append("--force")
    width_us.main()
    data = json.loads(collector["out"].read_text(encoding="utf-8"))
    assert data["universes"]["all"]["size"] == 4000 + len(ANCHORS)


def test_collector_stops_without_any_list(collector):
    collector["lists"] = {**collector["lists"], "all": []}
    with pytest.raises(width_us.Bail, match="all"):
        width_us.main()


# ---------------------------------------------------------------- 화면 연결
def test_api_serves_the_snapshot_and_explains_when_missing(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    monkeypatch.delenv("SUH_DH_DEMO", raising=False)
    monkeypatch.setattr(width, "DATA_FILE", str(tmp_path / "none.json"))
    res = client.get("/api/width")
    assert res.status_code == 503 and "width 워크플로" in res.json()["error"]

    monkeypatch.setenv("SUH_DH_DEMO", "1")
    demo = client.get("/api/width").json()
    assert demo["demo"] is True
    assert set(demo["universes"]) == {k for k, _ in width.UNIVERSES}


def test_committed_snapshot_matches_the_current_format():
    """화면은 이 파일을 그대로 그린다 — 정의를 바꾸고 다시 안 만들면 여기서 잡힌다."""
    data = width.load(str(ROOT / "data" / "width.json"))
    assert data["schema"] == width.SCHEMA and data["demo"] is False
    for uni in data["universes"].values():
        assert all(len(uni[f]) == len(data["dates"]) for f in width.FIELDS)
