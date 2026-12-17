from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

try:
    from pykrx import stock as krx
except ImportError:
    krx = None

try:
    import OpenDartReader
except ImportError:
    OpenDartReader = None

CACHE_DIR = Path(".cache_scanner")
CACHE_DIR.mkdir(exist_ok=True)


def get_latest_trading_date() -> str:
    """가장 최근 KRX 영업일(YYYYMMDD)을 반환합니다."""
    if krx is None:
        return dt.date.today().strftime("%Y%m%d")
    today = dt.date.today()
    for offset in range(10):
        d = (today - dt.timedelta(days=offset)).strftime("%Y%m%d")
        try:
            df = krx.get_market_ohlcv_by_ticker(d, market="KOSPI")
            if df is not None and not df.empty and df["거래량"].sum() > 0:
                return d
        except Exception:
            continue
    return today.strftime("%Y%m%d")


def get_trading_dates_back(end_date: str, n_days: int = 30) -> List[str]:
    """end_date 기준 과거 영업일 목록(오래된 순)을 반환합니다."""
    if krx is None:
        return []
    end_dt = dt.datetime.strptime(end_date, "%Y%m%d").date()
    start_dt = end_dt - dt.timedelta(days=max(int(n_days * 1.9), 45))
    try:
        idx = krx.get_market_ohlcv_by_date(
            start_dt.strftime("%Y%m%d"), end_date, "005930"
        ).index
        dates = [d.strftime("%Y%m%d") for d in idx]
        return dates[-n_days:]
    except Exception:
        return [end_date]


def build_ticker_map(trade_date: str) -> pd.DataFrame:
    """KOSPI + KOSDAQ 전 종목 코드, 종목명, 시장 정보를 조회합니다."""
    if krx is None:
        raise RuntimeError("pykrx 패키지가 설치되어 있지 않습니다.")

    rows = []
    for market in ("KOSPI", "KOSDAQ"):
        tickers = krx.get_market_ticker_list(trade_date, market=market)
        for t in tickers:
            try:
                name = krx.get_market_ticker_name(t)
                rows.append({"code": t, "name": name, "market": market})
            except Exception:
                continue
    return pd.DataFrame(rows)


def resolve_ticker(query: str, trade_date: Optional[str] = None) -> Optional[Dict[str, str]]:
    """종목명 또는 6자리 종목코드로 KRX 종목 정보를 찾습니다."""
    q = query.strip()
    if not q or krx is None:
        return None
    tdate = trade_date or get_latest_trading_date()

    # 6자리 코드 직접 입력
    if re.fullmatch(r"\d{6}", q):
        try:
            name = krx.get_market_ticker_name(q)
            if name:
                kospi_set = set(krx.get_market_ticker_list(tdate, market="KOSPI"))
                market = "KOSPI" if q in kospi_set else "KOSDAQ"
                return {"code": q, "name": name, "market": market}
        except Exception:
            return None

    # 이름 매칭
    q_low = q.lower()
    for market in ("KOSPI", "KOSDAQ"):
        try:
            tickers = krx.get_market_ticker_list(tdate, market=market)
        except Exception:
            continue
        exact = None
        partial = None
        for t in tickers:
            name = krx.get_market_ticker_name(t)
            if name.lower() == q_low:
                exact = {"code": t, "name": name, "market": market}
                break
            if partial is None and q_low in name.lower():
                partial = {"code": t, "name": name, "market": market}
        if exact:
            return exact
        if partial:
            return partial
    return None


def _get_sector_map(trade_date: str) -> Dict[str, str]:
    """KRX 업종 분류(티커 -> 업종명) 맵을 가져옵니다."""
    sector_map: Dict[str, str] = {}
    if krx is None:
        return sector_map
    for market in ("KOSPI", "KOSDAQ"):
        try:
            df = krx.get_market_sector_classifications(trade_date, market=market)
            if df is not None and not df.empty and "업종명" in df.columns:
                for code, row in df.iterrows():
                    sec = str(row["업종명"]).strip()
                    if sec and sec != "nan":
                        sector_map[str(code)] = sec
        except Exception:
            continue
    return sector_map


def scan_theme_candidates(
    min_return_5d: float = 15.0,
    min_vol_mult: float = 2.0,
    min_up_days: int = 3,
    min_mcap_eok: int = 1000,
    max_stocks: int = 1200,
    ignore_cache: bool = False,
    progress_callback=None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    실제 KRX 데이터로 최근 5거래일 수급 급등 후보를 스캔하고 업종(테마)별로 묶어 반환합니다.
    """
    if krx is None:
        raise RuntimeError("pykrx 패키지가 필요합니다. pip install pykrx 로 설치해 주세요.")

    trade_date = get_latest_trading_date()
    cache_file = CACHE_DIR / f"scan_{trade_date}_{max_stocks}.json"

    raw_rows: List[Dict[str, Any]] = []
    if not ignore_cache and cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached = json.load(f)
                raw_rows = cached.get("rows", [])
        except Exception:
            raw_rows = []

    if not raw_rows:
        if progress_callback:
            progress_callback(0.05, f"최근 영업일({trade_date}) 시가총액·업종 정보 조회 중...")

        cap_frames = []
        for market in ("KOSPI", "KOSDAQ"):
            try:
                cdf = krx.get_market_cap_by_ticker(trade_date, market=market)
                if cdf is not None and not cdf.empty:
                    cdf = cdf.copy()
                    cdf["market"] = market
                    cap_frames.append(cdf)
            except Exception:
                continue

        if not cap_frames:
            raise RuntimeError("KRX 시가총액 데이터를 불러오지 못했습니다. 네트워크 상태를 확인하세요.")

        all_cap = pd.concat(cap_frames)
        # 거래대금/시가총액 상위 max_stocks 개 선정 (우선주/스팩 일부 자동 제외 효과)
        all_cap = all_cap.sort_values("시가총액", ascending=False).head(max_stocks)
        sector_map = _get_sector_map(trade_date)

        dates = get_trading_dates_back(trade_date, n_days=25)
        if len(dates) < 6:
            raise RuntimeError("최근 거래일 데이터를 충분히 가져오지 못했습니다.")

        recent_5_dates = dates[-6:]  # 5일 수익률 계산용(기준일 포함 6개 종가)
        avg20_dates = dates[-21:-1]  # 직전 20일 평균 거래량

        if progress_callback:
            progress_callback(0.15, f"최근 {len(dates)}거래일 전 종목 시세 매트릭스 수집 중...")

        # 날짜별 OHLCV 일괄 조회 (종목별 루프보다 훨씬 빠름!)
        close_dict: Dict[str, pd.Series] = {}
        vol_dict: Dict[str, pd.Series] = {}
        val_dict: Dict[str, pd.Series] = {}

        total_d = len(dates)
        for i, d in enumerate(dates):
            if progress_callback:
                pct = 0.15 + 0.65 * ((i + 1) / total_d)
                progress_callback(pct, f"KRX 시세 스캔 중... ({i + 1}/{total_d} 영업일 · {d})")
            frames = []
            for market in ("KOSPI", "KOSDAQ"):
                try:
                    df_d = krx.get_market_ohlcv_by_ticker(d, market=market)
                    if df_d is not None and not df_d.empty:
                        frames.append(df_d[["종가", "거래량", "거래대금"]])
                except Exception:
                    continue
            if frames:
                merged = pd.concat(frames)
                merged = merged[~merged.index.duplicated(keep="first")]
                close_dict[d] = merged["종가"]
                vol_dict[d] = merged["거래량"]
                val_dict[d] = merged["거래대금"]

        if progress_callback:
            progress_callback(0.85, "수급·거래량 배수·상승일 계산 및 테마 그룹핑 중...")

        close_df = pd.DataFrame(close_dict)
        vol_df = pd.DataFrame(vol_dict)
        val_df = pd.DataFrame(val_dict)

        for code, cap_row in all_cap.iterrows():
            code_str = str(code)
            if code_str not in close_df.index:
                continue
            closes = close_df.loc[code_str].reindex(recent_5_dates).dropna()
            if len(closes) < 2 or closes.iloc[0] <= 0 or closes.iloc[-1] <= 0:
                continue

            ret_5d = float((closes.iloc[-1] / closes.iloc[0] - 1.0) * 100.0)
            diffs = closes.diff().dropna()
            up_days = int((diffs > 0).sum())

            today_vol = float(vol_df.loc[code_str].get(trade_date, 0) or 0)
            hist_vols = vol_df.loc[code_str].reindex(avg20_dates).dropna()
            avg_vol_20 = float(hist_vols.mean()) if len(hist_vols) > 0 else 0.0
            vol_mult = float(today_vol / avg_vol_20) if avg_vol_20 > 0 else 0.0

            trade_val_eok = float((val_df.loc[code_str].get(trade_date, 0) or 0) / 1e8)
            mcap_eok = float(cap_row["시가총액"] / 1e8)

            try:
                name = krx.get_market_ticker_name(code_str)
            except Exception:
                continue
            if "스팩" in name or name.endswith("우") or name.endswith("우B"):
                continue

            raw_rows.append(
                {
                    "code": code_str,
                    "name": name,
                    "market": str(cap_row["market"]),
                    "sector": sector_map.get(code_str, "기타 업종"),
                    "close": int(closes.iloc[-1]),
                    "ret_5d": round(ret_5d, 2),
                    "vol_mult": round(vol_mult, 2),
                    "up_days": up_days,
                    "mcap_eok": round(mcap_eok, 0),
                    "trade_val_eok": round(trade_val_eok, 1),
                }
            )

        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({"trade_date": trade_date, "rows": raw_rows}, f, ensure_ascii=False)
        except Exception:
            pass

    # 필터 적용
    filtered = [
        r
        for r in raw_rows
        if r["ret_5d"] >= min_return_5d
        and r["vol_mult"] >= min_vol_mult
        and r["up_days"] >= min_up_days
        and r["mcap_eok"] >= min_mcap_eok
    ]

    # 업종(테마)별 그룹핑
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in filtered:
        grouped.setdefault(item["sector"], []).append(item)

    themes: List[Dict[str, Any]] = []
    for sector_name, stocks in grouped.items():
        stocks_sorted = sorted(
            stocks, key=lambda x: (x["ret_5d"], x["vol_mult"]), reverse=True
        )
        for idx, s in enumerate(stocks_sorted):
            s["role"] = "대장주" if idx == 0 else "수혜주"
            s["reason"] = (
                f"5일 누적 +{s['ret_5d']:.1f}% · 거래량 {s['vol_mult']:.1f}배 · "
                f"거래대금 {s['trade_val_eok']:,.0f}억 · 시총 {s['mcap_eok']:,.0f}억"
            )
        themes.append(
            {
                "name": sector_name,
                "max_ret": max(s["ret_5d"] for s in stocks_sorted),
                "max_vol": max(s["vol_mult"] for s in stocks_sorted),
                "avg_ret": round(float(np.mean([s["ret_5d"] for s in stocks_sorted])), 2),
                "surge_count": sum(1 for s in stocks_sorted if s["ret_5d"] >= 20),
                "stocks": stocks_sorted,
            }
        )

    themes.sort(key=lambda t: (t["max_ret"], len(t["stocks"])), reverse=True)

    meta = {
        "trade_date": trade_date,
        "total_scanned": len(raw_rows),
        "total_candidates": len(filtered),
        "total_themes": len(themes),
        "cache_used": (not ignore_cache and cache_file.exists()),
    }
    if progress_callback:
        progress_callback(1.0, "스캔 완료")
    return themes, meta


def fetch_news_headlines(stock_name: str, limit: int = 8) -> List[Dict[str, str]]:
    """Google News 한국어 RSS를 통해 최근 뉴스 헤드라인을 조회합니다."""
    q = urllib.parse.quote(f"{stock_name} 주가 OR 실적 OR 공시")
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    items: List[Dict[str, str]] = []
    try:
        resp = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            return items
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item")[:limit]:
            title = item.findtext("title") or ""
            pub = item.findtext("pubDate") or ""
            link = item.findtext("link") or ""
            items.append({"title": title.strip(), "pub_date": pub[:16], "link": link})
    except Exception:
        return items
    return items


def fetch_dart_info(
    code: str, dart_api_key: str
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """OpenDART API 키가 있을 때 최근 3개월 공시와 최근 분기 재무 요약을 조회합니다."""
    disclosures: List[Dict[str, str]] = []
    financials: Dict[str, Any] = {}
    if not dart_api_key or OpenDartReader is None:
        return disclosures, financials

    try:
        dart = OpenDartReader(dart_api_key.strip())
        end = dt.date.today()
        start = end - dt.timedelta(days=95)

        disc_df = dart.list(code, start=start.strftime("%Y-%m-%d"), end=end.strftime("%Y-%m-%d"))
        if disc_df is not None and not disc_df.empty:
            for _, row in disc_df.head(10).iterrows():
                disclosures.append(
                    {
                        "date": str(row.get("rcept_dt", "")),
                        "title": str(row.get("report_nm", "")),
                        "filer": str(row.get("flr_nm", "")),
                    }
                )

        # 최근 사업/분기 재무제표 조회 (최신 연도 -> 전년도 순 시도)
        for year in (end.year, end.year - 1):
            for reprt_code, label in (
                ("11014", "3분기"),
                ("11012", "반기"),
                ("11013", "1분기"),
                ("11011", "사업보고서"),
            ):
                try:
                    fin_df = dart.finstate(code, year, reprt_code=reprt_code)
                    if fin_df is not None and not fin_df.empty:
                        sub = fin_df[fin_df["fs_div"] == "CFS"]
                        if sub.empty:
                            sub = fin_df
                        for acc in ("매출액", "영업이익", "당기순이익", "부채총계", "자본총계"):
                            m = sub[sub["account_nm"].str.contains(acc, na=False)]
                            if not m.empty:
                                raw_val = str(m.iloc[0].get("thstrm_amount", "")).replace(",", "")
                                if raw_val and raw_val.lstrip("-").isdigit():
                                    financials[acc] = int(raw_val)
                        if "매출액" in financials:
                            financials["period"] = f"{year}년 {label}"
                            if financials.get("자본총계"):
                                financials["debt_ratio"] = round(
                                    financials.get("부채총계", 0) / financials["자본총계"] * 100.0, 2
                                )
                            if financials.get("매출액"):
                                financials["op_margin"] = round(
                                    financials.get("영업이익", 0) / financials["매출액"] * 100.0, 2
                                )
                            return disclosures, financials
                except Exception:
                    continue
    except Exception:
        pass
    return disclosures, financials


def fetch_stock_full_data(
    query: str, dart_api_key: str = ""
) -> Dict[str, Any]:
    """
    단일 종목의 실제 KRX 시세·차트·밸류에이션·외국인/기관 수급·뉴스·(선택)DART 정보를 수집합니다.
    """
    if krx is None:
        raise RuntimeError("pykrx 패키지가 설치되어 있지 않습니다.")

    trade_date = get_latest_trading_date()
    info = resolve_ticker(query, trade_date=trade_date)
    if not info:
        raise ValueError(f"'{query}'에 해당하는 KOSPI/KOSDAQ 종목을 찾을 수 없습니다.")

    code = info["code"]
    name = info["name"]
    market = info["market"]

    end_dt = dt.datetime.strptime(trade_date, "%Y%m%d").date()
    start_1y = (end_dt - dt.timedelta(days=365)).strftime("%Y%m%d")
    start_45d = (end_dt - dt.timedelta(days=50)).strftime("%Y%m%d")

    # 1. 1년 OHLCV
    ohlcv = krx.get_market_ohlcv_by_date(start_1y, trade_date, code)
    if ohlcv is None or ohlcv.empty:
        raise RuntimeError(f"{name}({code}) 시세 데이터를 불러오지 못했습니다.")

    ohlcv = ohlcv.copy()
    ohlcv["MA5"] = ohlcv["종가"].rolling(5).mean()
    ohlcv["MA20"] = ohlcv["종가"].rolling(20).mean()
    ohlcv["MA60"] = ohlcv["종가"].rolling(60).mean()

    last_close = int(ohlcv["종가"].iloc[-1])
    high_52w = int(ohlcv["고가"].max())
    low_52w = int(ohlcv["저가"].min())
    pct_of_high = round(last_close / high_52w * 100.0, 1) if high_52w > 0 else 0.0
    from_high_pct = round((last_close / high_52w - 1.0) * 100.0, 1) if high_52w > 0 else 0.0

    # 최근 5일 수익률 & 20일 거래량 배수
    ret_5d = (
        round((ohlcv["종가"].iloc[-1] / ohlcv["종가"].iloc[-6] - 1.0) * 100.0, 2)
        if len(ohlcv) >= 6
        else 0.0
    )
    vol_today = float(ohlcv["거래량"].iloc[-1])
    vol_avg20 = float(ohlcv["거래량"].iloc[-21:-1].mean()) if len(ohlcv) >= 21 else float(ohlcv["거래량"].mean())
    vol_mult = round(vol_today / vol_avg20, 2) if vol_avg20 > 0 else 0.0

    ma5 = float(ohlcv["MA5"].iloc[-1]) if pd.notna(ohlcv["MA5"].iloc[-1]) else last_close
    ma20 = float(ohlcv["MA20"].iloc[-1]) if pd.notna(ohlcv["MA20"].iloc[-1]) else last_close
    ma60 = float(ohlcv["MA60"].iloc[-1]) if pd.notna(ohlcv["MA60"].iloc[-1]) else last_close

    if ma5 > ma20 > ma60:
        ma_align = "정배열 (5일 > 20일 > 60일)"
    elif ma5 < ma20 < ma60:
        ma_align = "역배열 (5일 < 20일 < 60일)"
    else:
        ma_align = "혼조/전환 구간"

    trend_60d_pct = (
        round((ohlcv["종가"].iloc[-1] / ohlcv["종가"].iloc[-60] - 1.0) * 100.0, 1)
        if len(ohlcv) >= 60
        else 0.0
    )

    box_16 = ohlcv.tail(16)
    box_high = int(box_16["고가"].max())
    box_low = int(box_16["저가"].min())

    # 2. 시가총액 & 밸류에이션
    mcap_eok = 0.0
    per = pbr = div_yield = 0.0
    try:
        cap_df = krx.get_market_cap_by_date(start_45d, trade_date, code)
        if cap_df is not None and not cap_df.empty:
            mcap_eok = round(float(cap_df["시가총액"].iloc[-1] / 1e8), 0)
    except Exception:
        pass

    try:
        fund_df = krx.get_market_fundamental_by_date(start_45d, trade_date, code)
        if fund_df is not None and not fund_df.empty:
            per = round(float(fund_df["PER"].iloc[-1]), 2)
            pbr = round(float(fund_df["PBR"].iloc[-1]), 2)
            div_yield = round(float(fund_df["DIV"].iloc[-1]), 2)
    except Exception:
        pass

    # 3. 외국인·기관 순매수 (최근 20거래일)
    flow_df = pd.DataFrame()
    foreign_20d_val = inst_20d_val = indiv_20d_val = 0
    try:
        raw_flow = krx.get_market_trading_value_by_date(start_45d, trade_date, code)
        if raw_flow is not None and not raw_flow.empty:
            flow_df = raw_flow.tail(20).copy()
            if "외국인합계" in flow_df.columns:
                foreign_20d_val = int(flow_df["외국인합계"].sum())
            if "기관합계" in flow_df.columns:
                inst_20d_val = int(flow_df["기관합계"].sum())
            if "개인" in flow_df.columns:
                indiv_20d_val = int(flow_df["개인"].sum())
    except Exception:
        pass

    # 4. 외국인 지분율
    foreign_ratio = None
    try:
        ex_df = krx.get_exhaustion_rates_of_foreign_investment_by_date(start_45d, trade_date, code)
        if ex_df is not None and not ex_df.empty and "지분율" in ex_df.columns:
            foreign_ratio = round(float(ex_df["지분율"].iloc[-1]), 2)
    except Exception:
        pass

    # 5. 업종 정보
    sector_map = _get_sector_map(trade_date)
    sector = sector_map.get(code, "미분류")

    # 6. 뉴스 및 DART
    news = fetch_news_headlines(name, limit=8)
    disclosures, financials = fetch_dart_info(code, dart_api_key)

    return {
        "code": code,
        "name": name,
        "market": market,
        "sector": sector,
        "trade_date": trade_date,
        "last_close": last_close,
        "mcap_eok": mcap_eok,
        "per": per,
        "pbr": pbr,
        "div_yield": div_yield,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "pct_of_high": pct_of_high,
        "from_high_pct": from_high_pct,
        "ret_5d": ret_5d,
        "vol_today": int(vol_today),
        "vol_mult": vol_mult,
        "ma5": round(ma5, 0),
        "ma20": round(ma20, 0),
        "ma60": round(ma60, 0),
        "ma_align": ma_align,
        "trend_60d_pct": trend_60d_pct,
        "box_high": box_high,
        "box_low": box_low,
        "foreign_20d_val_eok": round(foreign_20d_val / 1e8, 1),
        "inst_20d_val_eok": round(inst_20d_val / 1e8, 1),
        "indiv_20d_val_eok": round(indiv_20d_val / 1e8, 1),
        "foreign_ratio": foreign_ratio,
        "ohlcv": ohlcv,
        "flow_df": flow_df,
        "news": news,
        "disclosures": disclosures,
        "financials": financials,
    }
