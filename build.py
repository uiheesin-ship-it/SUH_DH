#!/usr/bin/env python3
"""Generate the static dashboard into ./site for GitHub Pages.

Run daily by .github/workflows/daily.yml. It fetches the 52-week-high list
(with reasons embedded) and per-ticker chart data, then copies the frontend.
The same frontend also runs against the live FastAPI backend locally; a
generated config.js flips it into "static" mode here.

Env:
  SUH_DH_BUILD_LIMIT  max tickers to fetch charts/reasons for (default 150)
  SUH_DH_DEMO=1       use sample data (for testing the build offline)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from app import charts, earnings, highs_extra, kr, news, screener

ROOT = Path(__file__).parent
SITE = ROOT / "site"
# 저장소에 **커밋되는** 스냅샷 자리. SITE 와 따로 둔다.
#
# 테스트가 build.main() 을 돌릴 때 SITE 만 tmp 로 돌려 놓으면, 데모 데이터가
# 이 자리(실제 대시보드 데이터)를 덮어쓴다. 실제로 그랬다 — 신고가 65종목이
# 데모 17종목으로, us_exchanges 7,084종목이 7종목으로 바뀐 채 커밋될 뻔했다.
# 상수로 빼 두면 테스트가 이것도 같이 돌릴 수 있다.
DATA = ROOT / "data"
STATIC = ROOT / "app" / "static"
LIMIT = int(os.environ.get("SUH_DH_BUILD_LIMIT", "150"))


# 브라우저가 옛 CSS/JS 를 계속 쓰는 걸 막는다.
#
# 페이지를 고쳐 배포해도 사용자 화면은 그대로인 일이 실제로 있었다 — GitHub Pages
# 가 에셋에 캐시 헤더를 붙이고, <script src="app.js"> 처럼 버전 표시가 없으면
# 브라우저가 옛 파일을 그대로 재사용하기 때문이다. 허브만 hub.css?v=2 로 손수
# 막고 있었는데, 그걸 전 페이지에 자동으로 적용한다.
_ASSET_RE = re.compile(r'\b(href|src)="(?!https?:|//)([^"?#]+\.(?:css|js))(?:\?[^"#]*)?((?:#[^"]*)?)"')


def stamp_assets(site: Path, stamp: str) -> int:
    """배포본의 모든 html 에서 로컬 css/js 참조에 ?v=<빌드시각> 을 붙인다."""
    n = 0
    for html in site.rglob("*.html"):
        text = html.read_text(encoding="utf-8")
        new = _ASSET_RE.sub(lambda m: f'{m.group(1)}="{m.group(2)}?v={stamp}{m.group(3)}"', text)
        if new != text:
            html.write_text(new, encoding="utf-8")
            n += 1
    return n


def _all_stocks(dashboard: dict) -> list[dict]:
    out = []
    for sec in dashboard["sectors"]:
        for ind in sec["industries"]:
            out.extend(ind["stocks"])
        out.extend(sec["stocks"])
    return out


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def publish_scan(dash: dict, site_path: Path, repo_path: Path,
                 min_universe: int = 150) -> bool:
    """Publish a scan result, but never clobber a good committed snapshot with a
    broken one. Two failure modes are guarded:

    1. 0 results — Korean data (FDR/Naver) intermittently fails from the US build
       server and returns 0; that 0 must not overwrite the last good snapshot.
    2. Tiny universe — a scan whose candidate universe is below `min_universe`
       (absolute floor) is a broken fetch, not a real screen.

    NOTE: universe COLLAPSE is now handled upstream in app/universe_cache.py — a
    throttled Finviz fetch is replaced with the last-good snapshot (or a bootstrap
    seed) BEFORE the scan runs, so a healthy-but-smaller fallback universe reaches
    here and SHOULD publish (fresh prices on a cached ticker list). Hence the guard
    here is only an absolute-floor backstop, not a relative "vs previous" check
    (which would wrongly reject a legitimate fallback universe).

    Returns True if the fresh result was published.
    """
    new_count = dash.get("count") or 0
    new_uni = dash.get("universe_size") or 0
    if not repo_path.exists():
        write_json(site_path, dash)
        write_json(repo_path, dash)
        return True
    try:
        prev = json.loads(repo_path.read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    broken = bool(new_count <= 0 or (new_uni and new_uni < int(min_universe)))
    if not broken:
        # Healthy (or deliberate fallback) scan — publish it and clear any stale marker.
        for k in ("stale", "stale_reason", "last_attempt", "last_attempt_universe",
                  "last_attempt_count"):
            dash.pop(k, None)
        write_json(site_path, dash)
        write_json(repo_path, dash)
        return True
    # Hiccup — keep the previous good snapshot but MARK it stale so the UI can
    # show a small "not updated" note next to the refresh time. The kept data
    # (stocks / universe_size) is unchanged, so the baseline stays honest;
    # a later healthy scan clears the marker.
    why = "0 results" if new_count <= 0 else f"universe too small ({new_uni})"
    print(f"  scan hiccup ({why}) — keeping committed {repo_path.name}, marked stale")
    kept = dict(prev)
    kept["stale"] = True
    kept["stale_reason"] = why
    kept["last_attempt"] = dash.get("built")
    kept["last_attempt_universe"] = new_uni
    kept["last_attempt_count"] = new_count
    write_json(site_path, kept)
    write_json(repo_path, kept)
    return False


# Which market groups get a fresh scan on this build.
#
# A scan re-reads the market, not the code — prices move daily, so the schedule
# below is about data freshness and has nothing to do with what changed in the
# repo. The three US screeners take roughly an hour each and the concurrency
# group serialises deploys behind them, so scanning when nobody asked for it
# costs far more than the stale snapshot it avoids.
#
#   workflow_dispatch -> whatever the run's `scan` input asked for. Default
#                        "none": a manual run is nearly always "deploy again",
#                        and the old behaviour (always scan everything) meant
#                        verifying a one-line KR fix blocked deploys for hours.
#   schedule          -> unchanged. The twice-daily heavy cron scans; the fast
#                        news/intraday crons set SUH_DH_SKIP_BASE=1 and skip.
#   push              -> never; reuse the committed snapshots.
SCAN_GROUPS = {
    "none": frozenset(),
    "kr-only": frozenset({"kr"}),
    "us-only": frozenset({"us"}),
    "all": frozenset({"us", "kr"}),
}


def scan_groups(event: str, skip_base: bool) -> frozenset:
    if event == "workflow_dispatch":
        choice = (os.environ.get("SUH_DH_SCAN") or "none").strip().lower()
        groups = SCAN_GROUPS.get(choice)
        if groups is None:      # unknown value -> deploy only, never a surprise scan
            print(f"  unknown SUH_DH_SCAN={choice!r}; scanning nothing (deploy only)")
            return frozenset()
        return groups
    if not skip_base and event == "schedule":
        return SCAN_GROUPS["all"]
    return frozenset()


def should_scan(group: str, force_env: str, repo_path: Path, groups: frozenset) -> bool:
    """A screener rescans when its group is selected, when its own force flag is
    set, or when it has no committed snapshot yet — that last case is what
    bootstraps a newly added screener no matter which mode the build runs in."""
    return (
        os.environ.get(force_env, "") == "1"
        or group in groups
        or not repo_path.exists()
    )


def repo_regime_api_base() -> str:
    """저장소에 적어 둔 Regime Lab 백엔드 주소 (app/static/regime/config.js).

    빌드 변수(SUH_DH_API_BASE)를 설정하지 않아도 공개 사이트에서 분석이 되도록,
    공개 URL 은 저장소에 그대로 둘 수 있게 한다(비밀값이 아니다). 다른 프로그램의
    동작은 건드리지 않고 regime 페이지에만 적용한다.
    """
    try:
        text = (STATIC / "regime" / "config.js").read_text(encoding="utf-8")
    except OSError:
        return ""
    for name in ("SUH_DH_API_BASE", "SUH_DH_REGIME_API_DEFAULT"):
        m = re.search(name + r'\s*=\s*"([^"]*)"', text)
        url = (m.group(1) if m else "").strip().rstrip("/")
        if url:
            return url
    return ""


def main() -> None:
    if SITE.exists():
        shutil.rmtree(SITE)
    # Copy frontend (hub + highs program) into the site root.
    shutil.copytree(STATIC, SITE)

    # Flip each program's frontend into static mode.
    built = datetime.now(timezone.utc).isoformat(timespec="seconds")
    static_cfg = (
        "window.SUH_DH_STATIC = true;\n"
        f'window.SUH_DH_BUILT = "{built}";\n'
    )
    # regime 은 다른 프로그램과 같은 구조(정적 UI + /api/regime/*)라, 정적 빌드에서는
    # SUH_DH_API_BASE 로 호스팅된 백엔드를 호출한다.
    for program in ("highs", "news", "earnings", "kr", "base", "flat", "turnaround", "krhighs", "krhighs60", "krbase", "backlog", "breadth", "width", "correl", "quarterly", "eai", "regime"):
        (SITE / program / "config.js").write_text(static_cfg, encoding="utf-8")

    # Optional: point the static earnings/kr pages at an always-on backend so
    # they can fetch *any* ticker (not just the pre-built ones). Set
    # SUH_DH_API_BASE to a hosted FastAPI URL (or your ngrok URL) at build time.
    api_base = os.environ.get("SUH_DH_API_BASE", "").strip()
    if api_base:
        # highs: real-time refresh. earnings/kr: any-ticker. base: chart fallback
        # for setups whose chart wasn't pre-built on a fast (scan-skipped) build.
        for program in ("earnings", "kr", "highs", "base", "flat", "turnaround", "krhighs", "krhighs60", "krbase", "backlog", "breadth", "width", "correl", "quarterly", "eai", "regime"):
            with (SITE / program / "config.js").open("a", encoding="utf-8") as f:
                f.write(f'window.SUH_DH_API_BASE = "{api_base}";\n')


    # 빌드 변수가 없으면 저장소에 적어 둔 Regime Lab 백엔드 주소를 그대로 쓴다.
    if not api_base:
        regime_api = repo_regime_api_base()
        if regime_api:
            with (SITE / "regime" / "config.js").open("a", encoding="utf-8") as f:
                f.write(f'window.SUH_DH_API_BASE = "{regime_api}";\n')

    # 에셋 캐시 무효화 — config.js 를 다 쓴 다음에 한 번만.
    stamp = built.replace("-", "").replace(":", "").replace("+0000", "")[:15]
    print(f"Stamping assets with ?v={stamp} ... {stamp_assets(SITE, stamp)} html files")

    # --- US 52-week highs: keep the last committed list visible up front ------
    # The list is now derived from the base scan (see the enrichment pass near
    # the end of this build) instead of Finviz's "New High" signal, which kept
    # getting the runner blocked. The base scan is heavy and runs later, so here
    # we just carry the previously committed list into the site so the page is
    # never momentarily empty; it's replaced with the fresh base-derived list at
    # the end of the build.
    try:
        repo_highs = DATA / "highs.json"
        if repo_highs.exists():
            shutil.copyfile(repo_highs, SITE / "data" / "highs.json")
        repo_meta = DATA / "meta.json"
        if repo_meta.exists():
            shutil.copyfile(repo_meta, SITE / "data" / "meta.json")
    except Exception as e:
        print(f"  carrying committed highs.json forward failed: {e}")

    # Earnings-AI (컨콜 투자 테마): publish the committed snapshot (data/eai/*.json,
    # produced by the eai.yml workflow which runs the LLM pipeline). The main
    # Pages build stays dependency-light — it just copies the latest snapshot,
    # exactly like base.json reuse. Missing snapshot = the page shows a friendly
    # "not generated yet" state.
    repo_eai = DATA / "eai"
    if repo_eai.exists():
        dst = SITE / "data" / "eai"
        shutil.copytree(repo_eai, dst, dirs_exist_ok=True)
        print(f"  eai snapshot published ({sum(1 for _ in repo_eai.rglob('*.json'))} json files).")
    else:
        print("  no data/eai snapshot yet (run the eai.yml workflow to generate).")

    # US ticker → exchange map (for the TradingView TXT export on base/flat).
    # Persist the repo copy so a build where the FDR listing hiccups reuses the
    # last good map instead of shipping an empty one.
    repo_exch = DATA / "us_exchanges.json"
    try:
        from app import exchanges
        emap = exchanges.us_exchange_map()
        if emap:
            write_json(SITE / "data" / "us_exchanges.json", emap)
            write_json(repo_exch, emap)
            print(f"  us exchange map: {len(emap)} symbols")
        elif repo_exch.exists():
            shutil.copyfile(repo_exch, SITE / "data" / "us_exchanges.json")
            print("  us exchange map empty — reusing committed us_exchanges.json")
    except Exception as e:
        print(f"  exchange map failed: {e}")
        if repo_exch.exists():
            shutil.copyfile(repo_exch, SITE / "data" / "us_exchanges.json")

    # Tickers that have curated guidance data — for the earnings side panel.
    # Grouped by the watchlist's sector order (names omitted in the UI).
    write_json(SITE / "data" / "guidance_tickers.json",
               {"tickers": earnings.guidance_tickers(),
                "groups": earnings.guidance_groups()})

    # Curated Korean tickers (grouped by sector) + their post-earnings drift.
    write_json(SITE / "data" / "kr_tickers.json",
               {"tickers": kr.kr_tickers(), "groups": kr.kr_groups()})
    # Pre-build only the curated-date tickers; the wider registered universe
    # (KOSPI 200 etc.) loads live via the backend (auto-fetches dates from Yahoo).
    print("Building Korean post-earnings drift ...")
    kr_built = []
    for t in kr.kr_prebuild_tickers():
        try:
            write_json(SITE / "data" / "kr" / f"{t}.json", kr.get_kr_drift(t))
            kr_built.append(t)
        except Exception as e:
            print(f"  kr drift {t} failed: {e}")
        time.sleep(0.3)  # be gentle with Yahoo
    write_json(SITE / "data" / "kr" / "_index.json", {"tickers": kr_built})
    print(f"  {len(kr_built)} Korean drift tables built (of {len(kr.kr_tickers())} registered).")

    # Global news digest (independent of the 52-week-high fetch; never let a
    # news failure abort the highs build or vice versa).
    print("Building global news digest ...")
    try:
        digest = news.get_news()
        write_json(SITE / "data" / "news.json", digest)
        # Also keep a tracked copy at the repo root so the Telegram job can send
        # exactly what the dashboard shows by reading this committed file
        # (no dependency on the published — possibly private — Pages URL).
        write_json(DATA / "news.json", digest)
        print(f"  {digest.get('count', 0)} news items selected.")
    except Exception as e:
        print(f"  news digest failed: {e}")
        write_json(
            SITE / "data" / "news.json",
            {"built": built, "count": 0, "items": [], "demo": False,
             "error": "news digest unavailable", "detail": str(e)},
        )

    # Post-earnings drift for the curated watchlist (tickers present in
    # data/guidance.json). Independent of the highs fetch — a failure here must
    # not abort the rest of the build.
    print("Building post-earnings drift for guidance tickers ...")
    try:
        gpath = DATA / "guidance.json"
        gdata = json.loads(gpath.read_text(encoding="utf-8")) if gpath.exists() else {}
        guided = [t for t in gdata if not t.startswith("_")] if isinstance(gdata, dict) else []
        # Curated guidance tickers + a default big-tech watchlist so the
        # published site ships with several ready tickers (override with
        # SUH_DH_DRIFT_TICKERS). Drift + EPS-consensus are automatic per ticker;
        # the guidance column fills in only where data/guidance.json has entries.
        # The full curated watchlist (semiconductors, big tech, optical, AI,
        # health, software, finance/consumer, defense, power, space). Pre-built
        # here so the published site ships these ready-to-load; the Stooq/NASDAQ
        # fallbacks in app/charts.py + app/earnings.py cover any other ticker.
        default_watch = (
            "MU,NVDA,AAPL,MSFT,GOOGL,GOOG,AMZN,META,AVGO,TSLA,AMD,TSM,ORCL,"
            "NFLX,CRM,QCOM,ASML,ARM,PLTR,SMCI,MRVL,ANET,INTC,ADBE,COIN,UBER,"
            "SHOP,PYPL,DIS,ABNB,PANW,NOW,SNDK,WDC,STX,AMAT,LRCX,KLAC,FORM,TER,"
            "TTMI,LITE,COHR,CIEN,AAOI,SITM,RMBS,AXTI,TSEM,ADI,TXN,MPWR,ON,WULF,"
            "NVTS,VICR,DELL,UMICY,ABBV,WMT,COST,ULTA,AAL,CRCL,SNOW,TEAM,CRWD,"
            "TWLO,APP,RDDT,INOD,POWL,HUBB,TLN,CEG,BWXT,OKLO,FSLR,NXT,ENPH,SEDG,"
            "ASTS,RKLB,LUNR,BKSY,DXYZ,ARBE,RR,SERV,RGTI,IONQ"
        )
        watchlist = [t.strip().upper() for t in
                     os.environ.get("SUH_DH_DRIFT_TICKERS", default_watch).split(",") if t.strip()]
        tickers = list(dict.fromkeys(guided + watchlist))  # de-dupe, keep order
        built_tickers = []
        for t in tickers:
            try:
                write_json(SITE / "data" / "drift" / f"{t}.json", earnings.get_drift(t))
                built_tickers.append(t)
            except Exception as e:
                print(f"  drift {t} failed: {e}")
            time.sleep(0.3)  # be gentle with Yahoo
        write_json(SITE / "data" / "drift" / "_index.json", {"tickers": built_tickers})
        print(f"  {len(built_tickers)} drift tables built.")
    except Exception as e:
        print(f"  drift build failed: {e}")
        write_json(SITE / "data" / "drift" / "_index.json", {"tickers": []})

    # Base screener. The scan is HEAVY (2y OHLCV for the whole candidate
    # universe) and Yahoo throttling makes its runtime unpredictable, so we only
    # run it on scheduled/manual builds (or the very first time). Ordinary code
    # pushes reuse the committed data/base.json so they deploy in a couple of
    # minutes instead of waiting 10-15 min for a rescan. Force with
    # SUH_DH_FORCE_BASE=1.
    repo_base = DATA / "base.json"
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    # SUH_DH_SKIP_BASE=1 forces reuse of the committed base.json even on a
    # scheduled run. The frequent intraday cron sets this so those builds stay
    # fast (the base scan is the single heaviest step, ~10-20 min); the
    # twice-daily heavy cron leaves it unset, so the base screen refreshes there.
    # Manual runs no longer imply a scan — see scan_groups().
    skip_base = os.environ.get("SUH_DH_SKIP_BASE", "") == "1"
    groups = scan_groups(event, skip_base)
    print(f"Scan selection: event={event or '(local)'} skip_base={skip_base} "
          f"-> {sorted(groups) or 'none (deploy only)'}")
    scan_base = should_scan("us", "SUH_DH_FORCE_BASE", repo_base, groups)
    if scan_base:
        print("Building base screener (full scan) ...")
        try:
            from app import base as base_screener

            payload = base_screener.run_scan(progress=True)
            if publish_scan(payload, SITE / "data" / "base.json", repo_base):
                chart_limit = int(os.environ.get("SUH_DH_BASE_CHART_LIMIT", "60"))
                for s in payload.get("stocks", [])[:chart_limit]:
                    t = s["ticker"]
                    cp = SITE / "data" / "chart" / f"{t}.json"
                    if cp.exists():
                        continue
                    try:
                        write_json(cp, charts.get_chart(t, "max"))
                    except Exception as e:
                        print(f"  base chart {t} failed: {e}")
                    time.sleep(0.3)
                print(f"  base screen: {payload.get('count')} setups "
                      f"(universe {payload.get('universe_size')}).")
            else:
                print(f"  base screen: universe collapsed ({payload.get('universe_size')}) "
                      f"— kept previous snapshot.")
        except Exception as e:
            print(f"  base screen failed: {e}")
            if repo_base.exists():
                shutil.copyfile(repo_base, SITE / "data" / "base.json")
            else:
                write_json(SITE / "data" / "base.json",
                           {"built": built, "count": 0, "universe_size": 0, "stocks": [],
                            "demo": False, "error": "base screen unavailable", "detail": str(e)})
    elif repo_base.exists():
        print("Reusing committed data/base.json (skipping base scan on push) ...")
        shutil.copyfile(repo_base, SITE / "data" / "base.json")

    # Flat Base Screener (US). Scan cadence is decided by scan_groups() — the
    # "us" group — exactly like the base screen. Force a single rescan with
    # SUH_DH_FORCE_FLAT=1. Charts share data/chart/ (US bars) with the base page.
    repo_flat = DATA / "flat.json"
    scan_flat = should_scan("us", "SUH_DH_FORCE_FLAT", repo_flat, groups)
    if scan_flat:
        print("Building flat screener (full scan) ...")
        try:
            from app import flat as flat_screener

            payload = flat_screener.run_scan(progress=True)
            if publish_scan(payload, SITE / "data" / "flat.json", repo_flat):
                chart_limit = int(os.environ.get("SUH_DH_FLAT_CHART_LIMIT", "60"))
                for s in payload.get("stocks", [])[:chart_limit]:
                    t = s["ticker"]
                    cp = SITE / "data" / "chart" / f"{t}.json"
                    if cp.exists():
                        continue
                    try:
                        write_json(cp, charts.get_chart(t, "max"))
                    except Exception as e:
                        print(f"  flat chart {t} failed: {e}")
                    time.sleep(0.3)
                print(f"  flat screen: {payload.get('count')} flat bases "
                      f"(universe {payload.get('universe_size')}).")
        except Exception as e:
            print(f"  flat screen failed: {e}")
            if repo_flat.exists():
                shutil.copyfile(repo_flat, SITE / "data" / "flat.json")
            else:
                write_json(SITE / "data" / "flat.json",
                           {"built": built, "count": 0, "universe_size": 0, "stocks": [],
                            "demo": False, "error": "flat screen unavailable", "detail": str(e)})
    elif repo_flat.exists():
        print("Reusing committed data/flat.json (skipping flat scan on push) ...")
        shutil.copyfile(repo_flat, SITE / "data" / "flat.json")

    # Turnaround Screener (US bottom bases). Scan cadence from scan_groups()
    # ("us" group), same as base/flat. Force with SUH_DH_FORCE_TURNAROUND=1.
    # Charts share data/chart/ (US bars) with the base and flat pages.
    repo_turn = DATA / "turnaround.json"
    scan_turn = should_scan("us", "SUH_DH_FORCE_TURNAROUND", repo_turn, groups)
    if scan_turn:
        print("Building turnaround screener (full scan) ...")
        try:
            from app import turnaround as turnaround_screener

            payload = turnaround_screener.run_scan(progress=True)
            if publish_scan(payload, SITE / "data" / "turnaround.json", repo_turn):
                chart_limit = int(os.environ.get("SUH_DH_TURNAROUND_CHART_LIMIT", "60"))
                for s in payload.get("stocks", [])[:chart_limit]:
                    t = s["ticker"]
                    cp = SITE / "data" / "chart" / f"{t}.json"
                    if cp.exists():
                        continue
                    try:
                        write_json(cp, charts.get_chart(t, "max"))
                    except Exception as e:
                        print(f"  turnaround chart {t} failed: {e}")
                    time.sleep(0.3)
                print(f"  turnaround screen: {payload.get('count')} bottom bases "
                      f"(universe {payload.get('universe_size')}).")
        except Exception as e:
            print(f"  turnaround screen failed: {e}")
            if repo_turn.exists():
                shutil.copyfile(repo_turn, SITE / "data" / "turnaround.json")
            else:
                write_json(SITE / "data" / "turnaround.json",
                           {"built": built, "count": 0, "universe_size": 0, "stocks": [],
                            "demo": False, "error": "turnaround screen unavailable",
                            "detail": str(e)})
    elif repo_turn.exists():
        print("Reusing committed data/turnaround.json (skipping turnaround scan on push) ...")
        shutil.copyfile(repo_turn, SITE / "data" / "turnaround.json")

    # Korean 52-week highs (KOSPI+KOSDAQ). Also heavy (per-ticker OHLCV), so it
    # follows the same cadence as the base screen: full scan on the 6-hourly cron
    # / manual dispatch, reuse the committed snapshot on pushes and intraday crons.
    repo_krh = DATA / "krhighs.json"
    scan_krh = should_scan("kr", "SUH_DH_FORCE_KRHIGHS", repo_krh, groups)
    if scan_krh:
        print("Building Korean 52-week highs (full scan) ...")
        try:
            from app import krhighs

            kr_dash = krhighs.get_dashboard()
            publish_scan(kr_dash, SITE / "data" / "krhighs.json", repo_krh)
            # Pre-build charts for the biggest new-high names via FDR (same-day),
            # keyed by 6-digit code (matches the frontend's /api/krchart lookup).
            from app import krdata
            kr_stocks = _all_stocks(kr_dash)
            kr_stocks.sort(key=lambda s: s.get("market_cap") or 0, reverse=True)
            for s in kr_stocks[:int(os.environ.get("SUH_DH_KRHIGHS_CHART_LIMIT", "40"))]:
                code = s.get("ticker")
                if not code:
                    continue
                cp = SITE / "data" / "chart" / f"{code}.json"
                if cp.exists():
                    continue
                try:
                    write_json(cp, krdata.kr_chart(code, s.get("market")))
                except Exception as e:
                    print(f"  kr chart {code} failed: {e}")
                time.sleep(0.2)
            print(f"  KR highs: {kr_dash.get('count')} stocks.")
        except Exception as e:
            print(f"  KR highs failed: {e}")
            if repo_krh.exists():
                shutil.copyfile(repo_krh, SITE / "data" / "krhighs.json")
            else:
                write_json(SITE / "data" / "krhighs.json",
                           {"count": 0, "sectors": [], "demo": False,
                            "error": "KR highs unavailable", "detail": str(e)})
    elif repo_krh.exists():
        print("Reusing committed data/krhighs.json (skipping KR scan on push) ...")
        shutil.copyfile(repo_krh, SITE / "data" / "krhighs.json")

    # Korean 60-trading-day highs — same universe/cadence as krhighs above, just a
    # shorter look-back window. Same full-scan-on-cron / reuse-on-push pattern.
    repo_krh60 = DATA / "krhighs60.json"
    scan_krh60 = should_scan("kr", "SUH_DH_FORCE_KRHIGHS60", repo_krh60, groups)
    if scan_krh60:
        print("Building Korean 60-day highs (full scan) ...")
        try:
            from app import krhighs60

            kr60_dash = krhighs60.get_dashboard()
            publish_scan(kr60_dash, SITE / "data" / "krhighs60.json", repo_krh60)
            # Pre-build charts for the biggest new-high names (Yahoo .KS/.KQ).
            kr60_stocks = _all_stocks(kr60_dash)
            kr60_stocks.sort(key=lambda s: s.get("market_cap") or 0, reverse=True)
            for s in kr60_stocks[:int(os.environ.get("SUH_DH_KRHIGHS60_CHART_LIMIT", "40"))]:
                sym = s.get("yahoo")
                if not sym:
                    continue
                cp = SITE / "data" / "chart" / f"{sym}.json"
                if cp.exists():
                    continue
                try:
                    write_json(cp, charts.get_chart(sym, "max"))
                except Exception as e:
                    print(f"  kr60 chart {sym} failed: {e}")
                time.sleep(0.3)
            print(f"  KR 60d highs: {kr60_dash.get('count')} stocks.")
        except Exception as e:
            print(f"  KR 60d highs failed: {e}")
            if repo_krh60.exists():
                shutil.copyfile(repo_krh60, SITE / "data" / "krhighs60.json")
            else:
                write_json(SITE / "data" / "krhighs60.json",
                           {"count": 0, "sectors": [], "demo": False,
                            "error": "KR 60d highs unavailable", "detail": str(e)})
    elif repo_krh60.exists():
        print("Reusing committed data/krhighs60.json (skipping KR scan on push) ...")
        shutil.copyfile(repo_krh60, SITE / "data" / "krhighs60.json")

    # Korean base screener (same heavy cadence as the US base screen).
    repo_krb = DATA / "krbase.json"
    scan_krb = should_scan("kr", "SUH_DH_FORCE_KRBASE", repo_krb, groups)
    if scan_krb:
        print("Building Korean base screener (full scan) ...")
        try:
            from app import base as base_screener

            payload = base_screener.run_scan_kr(progress=True)
            publish_scan(payload, SITE / "data" / "krbase.json", repo_krb)
            from app import krdata
            for s in payload.get("stocks", [])[:int(os.environ.get("SUH_DH_KRBASE_CHART_LIMIT", "40"))]:
                code = s.get("ticker")
                if not code:
                    continue
                cp = SITE / "data" / "chart" / f"{code}.json"
                if cp.exists():
                    continue
                try:
                    write_json(cp, krdata.kr_chart(code, s.get("market")))
                except Exception as e:
                    print(f"  krbase chart {code} failed: {e}")
                time.sleep(0.2)
            print(f"  KR base screen: {payload.get('count')} setups "
                  f"(universe {payload.get('universe_size')}).")
        except Exception as e:
            print(f"  KR base screen failed: {e}")
            if repo_krb.exists():
                shutil.copyfile(repo_krb, SITE / "data" / "krbase.json")
            else:
                write_json(SITE / "data" / "krbase.json",
                           {"built": built, "count": 0, "universe_size": 0, "stocks": [],
                            "demo": False, "error": "KR base screen unavailable", "detail": str(e)})
    elif repo_krb.exists():
        print("Reusing committed data/krbase.json (skipping KR base scan on push) ...")
        shutil.copyfile(repo_krb, SITE / "data" / "krbase.json")

    # Ensure EVERY build (including fast reuse builds that don't rescan) ships
    # same-day KR charts, so the KR pages never depend on the possibly-stale
    # hosted backend. Charts already written by the scan blocks above are skipped
    # via cp.exists(); reuse builds fill them in fresh via FDR (same-day, Naver).
    # Code-keyed to match the KR frontends' /api/krchart lookup.
    try:
        from app import krdata

        seen, picks = set(), []
        for fn in ("krbase.json", "krhighs.json", "krhighs60.json"):
            fp = SITE / "data" / fn
            if not fp.exists():
                continue
            try:
                snap = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                continue
            rows = snap.get("stocks") if snap.get("stocks") else (
                _all_stocks(snap) if snap.get("sectors") else [])
            for s in rows:
                code = s.get("ticker")
                if code and code not in seen:
                    seen.add(code)
                    picks.append((s.get("market_cap") or 0, code, s.get("market")))
        picks.sort(key=lambda p: p[0], reverse=True)
        limit = int(os.environ.get("SUH_DH_KR_CHART_LIMIT", "60"))
        fresh = 0
        for _, code, market in picks[:limit]:
            cp = SITE / "data" / "chart" / f"{code}.json"
            if cp.exists():
                continue
            try:
                write_json(cp, krdata.kr_chart(code, market))
                fresh += 1
            except Exception as e:
                print(f"  kr chart {code} failed: {e}")
            time.sleep(0.15)
        print(f"  KR charts ensured ({fresh} freshly built of top {min(limit, len(picks))}).")
    except Exception as e:
        print(f"  KR chart prebuild step failed: {e}")

    # Korean order backlog (수주잔고). Unlike the scans above this is NOT built
    # here: tools/kr_dart_backlog.py (the kr-backlog workflow) fetches it from
    # DART and commits data/kr_backlog.json. The dashboard build just publishes
    # the committed snapshot so GitHub Pages can read it statically.
    repo_bl = DATA / "kr_backlog.json"
    try:
        from app import backlog as backlog_mod

        # get_dashboard() reshapes the stored map into the list view + QoQ/YoY the
        # frontend reads (no network — it just reads the committed file).
        write_json(SITE / "data" / "kr_backlog.json", backlog_mod.get_dashboard())
        print(f"Publishing kr_backlog ({'present' if repo_bl.exists() else 'empty'}) ...")
    except Exception as e:
        print(f"  kr_backlog publish failed: {e}")
        write_json(SITE / "data" / "kr_backlog.json",
                   {"updated": None, "count": 0, "companies": [], "demo": False,
                    "note": "아직 수주잔고 데이터가 없습니다. kr-backlog 워크플로를 실행하세요."})

    # 티커 상관관계. 수집은 correl.yml(tools/correl_us.py)이 하고 data/correl.json
    # 을 커밋한다. 여기서는 커밋된 스냅샷을 배포본에 실어 나르기만 한다.
    try:
        (SITE / "data").mkdir(parents=True, exist_ok=True)
        src = DATA / "correl.json"
        if src.exists():
            shutil.copyfile(src, SITE / "data" / "correl.json")
            print(f"Publishing correl ({src.stat().st_size / 1e6:.1f}MB) ...")
        else:
            print("  no data/correl.json yet (run the correl.yml workflow).")
    except Exception as e:
        print(f"  correl publish failed: {e}")

    # 미장 마켓 브레스. 수집은 breadth.yml 워크플로(tools/breadth_us.py)가 하고
    # data/breadth_us.json(원본 시계열) + data/breadth.json(판정이 끝난 뷰)을
    # 커밋한다. 여기서는 커밋된 스냅샷을 배포본에 실어 나르기만 한다 — 수주잔고
    # 와 같은 방식. 뷰가 없으면(수집 전) 시계열에서 즉석으로 만들어 채운다.
    try:
        from app import breadth as breadth_mod

        (SITE / "data").mkdir(parents=True, exist_ok=True)
        for name in ("breadth_us.json", "breadth.json"):
            src = DATA / name
            if src.exists():
                shutil.copyfile(src, SITE / "data" / name)
        if not (SITE / "data" / "breadth.json").exists():
            write_json(SITE / "data" / "breadth.json", breadth_mod.get_breadth())
        view = json.loads((SITE / "data" / "breadth.json").read_text(encoding="utf-8"))
        comp = view.get("composite") or {}
        print(f"Publishing breadth (asof {view.get('asof')}, "
              f"종합 {comp.get('score')} {comp.get('regime') or '-'}) ...")
    except Exception as e:
        print(f"  breadth publish failed: {e}")

    # 시장 폭 탐색기. 수집은 width.yml(tools/width_us.py)이 하고 data/width.json 을
    # 커밋한다. 여기서는 커밋된 스냅샷을 배포본에 실어 나르기만 한다.
    src = DATA / "width.json"
    if src.exists():
        shutil.copyfile(src, SITE / "data" / "width.json")
        print(f"Publishing width ({src.stat().st_size / 1e3:.0f}KB) ...")
    else:
        print("  no data/width.json yet (run the width.yml workflow).")

    # US 52-week highs — DERIVED FROM THE BASE SCAN (Finviz-independent), then
    # enriched per-ticker with reasons + charts + true ATH. Finviz's "New High"
    # signal kept getting the runner blocked, freezing the list; the base scan
    # already has the bars and its universe survives a Finviz block, so we read
    # the new-high flag it writes (today's close ≥ prior-252-session closing high).
    print("Building 52-week highs from the base scan ...")
    from app import ushighs
    repo_highs = DATA / "highs.json"
    base_payload = {}
    try:
        base_site = SITE / "data" / "base.json"
        if base_site.exists():
            base_payload = json.loads(base_site.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  could not read base.json: {e}")

    derived = ushighs.has_support(base_payload)
    if derived:
        dashboard = ushighs.dashboard_from_base(base_payload)
        dashboard["built"] = built
        print(f"  {dashboard.get('count')} new highs (data as of {dashboard.get('data_asof')}).")
    elif repo_highs.exists():
        # base.json predates the new-high flag (first build after the upgrade):
        # keep the last committed list so the page isn't emptied. The next heavy
        # base scan produces the real base-derived list.
        dashboard = json.loads(repo_highs.read_text(encoding="utf-8"))
        print(f"  base.json has no new-high flag yet — reusing committed list "
              f"({dashboard.get('count', 0)} stocks).")
    else:
        dashboard = {"count": 0, "sectors": [], "stocks": [], "built": built,
                     "data_asof": None, "source": "base-scan",
                     "note": "base scan has not produced the new-high list yet."}
        print("  no base new-high support and no committed list — leaving it empty.")

    stocks = _all_stocks(dashboard)
    # Most important (largest) names first so we never run out of budget on them.
    stocks.sort(key=lambda s: s.get("market_cap") or 0, reverse=True)
    print(f"  {len(stocks)} tickers in the list.")

    fetched = 0
    for s in stocks[:LIMIT]:
        ticker = s["ticker"]
        try:
            s["reason"] = charts.get_reason(ticker)
        except Exception as e:
            print(f"  reason {ticker} failed: {e}")
            s["reason"] = {"news": [], "earnings_recent": False, "earnings_date": None}
        try:
            chart = charts.get_chart(ticker, "max")
            write_json(SITE / "data" / "chart" / f"{ticker}.json", chart)
            # True ATH (사상 최고가): latest close vs the full-range peak close/high.
            peak = highs_extra.ath_from_chart(chart)
            price = s.get("price")
            if peak is not None and price is not None:
                s["ath"] = price >= peak * highs_extra.ATH_EPS
            # 전일대비 fallback from close if missing.
            if s.get("change_pct") is None:
                closes = [c for c in (chart.get("close") or []) if c is not None]
                if len(closes) >= 2 and closes[-2]:
                    s["change_pct"] = round((closes[-1] / closes[-2] - 1) * 100, 2)
        except Exception as e:
            print(f"  chart {ticker} failed: {e}")
        fetched += 1
        if fetched % 20 == 0:
            print(f"  ... {fetched} processed")
        time.sleep(0.3)  # be gentle with Yahoo

    # Record today's bucket for the 신고가 추이 charts (only for a fresh list).
    all_rows = _all_stocks(dashboard)
    if derived and dashboard.get("count"):
        hist = highs_extra.update_history(all_rows)
        write_json(SITE / "data" / "highs_history.json", hist)
    elif highs_extra.HISTORY_PATH.exists():
        shutil.copyfile(highs_extra.HISTORY_PATH, SITE / "data" / "highs_history.json")

    write_json(SITE / "data" / "highs.json", dashboard)
    if derived:
        write_json(DATA / "highs.json", dashboard)   # repo copy for raw fetch
        meta = {"built": built, "count": dashboard.get("count", 0), "charts": fetched,
                "data_asof": dashboard.get("data_asof"), "source": "base-scan"}
        write_json(SITE / "data" / "meta.json", meta)
        write_json(DATA / "meta.json", meta)
    print(f"Done. Built {built}, {fetched} charts, source={dashboard.get('source')}, "
          f"data_asof={dashboard.get('data_asof')}, site -> {SITE}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise
