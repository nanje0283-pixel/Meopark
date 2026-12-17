from __future__ import annotations

import datetime as dt
import json
import math
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

# pykrx 는 이제 '국내에서 돌릴 때의 보조 폴백'입니다.
# Streamlit Community Cloud(해외 IP)에서는 data.krx.co.kr 접속이 막히므로
# 기본 데이터 소스는 네이버 금융(m.stock.naver.com / fchart.stock.naver.com / ac.stock.naver.com)입니다.
try:
    from pykrx import stock as krx
except ImportError:
    krx = None

try:
    import OpenDartReader
except ImportError:
    OpenDartReader = None


CACHE_DIR = Path(".cache_scanner")
try:
    CACHE_DIR.mkdir(exist_ok=True)
except Exception:
    pass

KST = dt.timezone(dt.timedelta(hours=9))

NAVER_DATA_SOURCE = "네이버 금융 (stock.naver.com)"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Referer": "https://m.stock.naver.com/",
}

_thread_local = threading.local()


def _session() -> requests.Session:
    """스레드별 requests.Session (커넥션 재사용으로 스캔 속도 확보)."""
    sess = getattr(_thread_local, "sess", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(_HEADERS)
        _thread_local.sess = sess
    return sess


def _http_get(
    url: str, timeout: float = 10.0, retries: int = 2, encoding: Optional[str] = None
):
    """네이버 금융 GET 요청 (짧은 재시도 포함). encoding 이 있으면 디코딩된 문자열 반환."""
    last_err: Optional[BaseException] = None
    for attempt in range(max(int(retries), 0) + 1):
        try:
            resp = _session().get(url, timeout=timeout)
            if resp.status_code == 200 and resp.content:
                if encoding:
                    return resp.content.decode(encoding, "replace")
                return resp
            last_err = RuntimeError(f"HTTP {resp.status_code}")
        except Exception as exc:  # noqa: BLE001 - 네트워크 예외는 재시도 후 보고
            last_err = exc
        if attempt < retries:
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError(f"네이버 금융 요청 실패: {last_err} ({url})")


def _naver_json(url: str, timeout: float = 10.0, retries: int = 2):
    resp = _http_get(url, timeout=timeout, retries=retries)
    return resp.json()


# ---------------------------------------------------------------------------
# 숫자 파싱 유틸 ("1,234", "+15,864", "2.73%", "N/A", "1조 6,178억" ...)
# ---------------------------------------------------------------------------

def _num(text: Any) -> Optional[float]:
    if text is None:
        return None
    s = str(text).strip().replace(",", "").replace(" ", "")
    if not s or s.upper() in {"N/A", "NA", "-", "NAN", "NULL"}:
        return None
    s = s.replace("원", "").replace("배", "").replace("%", "")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None


def _eok_from_text(text: Any) -> Optional[float]:
    """'1조 6,178억' / '846억' 같은 한글 표기를 억원 숫자로 변환."""
    if text is None:
        return None
    s = str(text).replace(",", "").replace(" ", "")
    if not s or s.upper() == "N/A":
        return None
    total = 0.0
    jo = re.search(r"(-?[\d.]+)조", s)
    if jo:
        total += float(jo.group(1)) * 10000.0
    eok = re.search(r"(-?[\d.]+)억", s)
    if eok:
        total += float(eok.group(1))
    if total:
        return total
    return _num(s)


def _market_from_type_code(type_code: Any) -> str:
    t = str(type_code or "").upper()
    if t in {"KOSPI", "KS"}:
        return "KOSPI"
    if t in {"KOSDAQ", "KQ"}:
        return "KOSDAQ"
    return "KOSPI"


def _market_from_basic(d: Dict[str, Any]) -> str:
    ex = d.get("stockExchangeType") or {}
    code = str(ex.get("code") or "")
    if code:
        return _market_from_type_code(code)
    sosok = str(d.get("sosok") or "")
    return "KOSDAQ" if sosok == "1" else "KOSPI"


# ---------------------------------------------------------------------------
# 네이버 일봉(OHLCV)
# ---------------------------------------------------------------------------

def _naver_daily_ohlcv(code: str, count: int = 300) -> pd.DataFrame:
    """네이버 fchart 일봉(OHLCV). 해외 IP에서도 동작하는 엔드포인트."""
    cnt = int(max(count, 25))
    url = (
        f"https://fchart.stock.naver.com/sise.nhn?symbol={code}"
        f"&timeframe=day&count={cnt}&requestType=0"
    )
    text = _http_get(url, timeout=10.0, retries=2, encoding="euc-kr")

    rows: List[Tuple[dt.datetime, float, float, float, float, float]] = []
    for m in re.finditer(r'<item data="([^"]+)"', text):
        parts = m.group(1).split("|")
        if len(parts) < 6:
            continue
        try:
            day = dt.datetime.strptime(parts[0].strip(), "%Y%m%d")
            o, h, l, c, v = (float(parts[i]) for i in range(1, 6))
        except (ValueError, TypeError):
            continue
        rows.append((day, o, h, l, c, v))

    if not rows:
        raise RuntimeError(f"{code} 일봉 데이터를 네이버 금융에서 받지 못했습니다.")

    rows.sort(key=lambda r: r[0])
    idx = pd.DatetimeIndex([r[0] for r in rows])
    df = pd.DataFrame(
        {
            "시가": [r[1] for r in rows],
            "고가": [r[2] for r in rows],
            "저가": [r[3] for r in rows],
            "종가": [r[4] for r in rows],
            "거래량": [r[5] for r in rows],
        },
        index=idx,
    )
    df.index.name = "날짜"
    for col in ("시가", "고가", "저가", "종가"):
        df[col] = df[col].round(0).astype("int64")
    df["거래량"] = df["거래량"].round(0).astype("int64")
    # fchart 는 거래대금을 주지 않으므로 '종가 x 거래량' 근사치로 채웁니다.
    df["거래대금"] = (df["종가"] * df["거래량"]).astype("int64")
    df["등락률"] = df["종가"].pct_change().mul(100.0).round(2).fillna(0.0)
    return df


def _krx_daily_ohlcv(code: str, count: int = 300) -> pd.DataFrame:
    """pykrx 폴백(국내 네트워크에서만 동작)."""
    if krx is None:
        raise RuntimeError("pykrx 패키지가 설치되어 있지 않습니다.")
    end = dt.date.today()
    start = end - dt.timedelta(days=int(max(count, 60) * 1.7))
    df = krx.get_market_ohlcv_by_date(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), code)
    if df is None or df.empty:
        raise RuntimeError(f"{code} 일봉 데이터를 불러오지 못했습니다.")
    df = df.copy()
    df.index = pd.DatetimeIndex(df.index)
    df.index.name = "날짜"
    for col in ("시가", "고가", "저가", "종가", "거래량", "거래대금"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype("int64")
    return df


def _fetch_ohlcv(code: str, count: int = 300, allow_krx_fallback: bool = True) -> pd.DataFrame:
    """일봉 OHLCV: 네이버 우선, 실패 시 pykrx 폴백."""
    try:
        return _naver_daily_ohlcv(code, count=count)
    except Exception:
        if allow_krx_fallback and krx is not None:
            return _krx_daily_ohlcv(code, count=count)
        raise


# ---------------------------------------------------------------------------
# 거래일 계산
# ---------------------------------------------------------------------------

def get_latest_trading_date() -> str:
    """가장 최근 거래일(YYYYMMDD). 장중이면 당일(진행 중 봉) 기준입니다."""
    try:
        df = _naver_daily_ohlcv("005930", count=5)
        return df.index[-1].strftime("%Y%m%d")
    except Exception:
        pass
    if krx is not None:
        today = dt.date.today()
        for offset in range(10):
            d = (today - dt.timedelta(days=offset)).strftime("%Y%m%d")
            try:
                df = krx.get_market_ohlcv_by_ticker(d, market="KOSPI")
                if df is not None and not df.empty and df["거래량"].sum() > 0:
                    return d
            except Exception:
                continue
    return dt.datetime.now(KST).strftime("%Y%m%d")


def _completed_trade_date() -> str:
    """마지막으로 '마감된' 거래일. 장중(또는 장 마감 직후 15:40 이전)이면 직전 거래일."""
    try:
        df = _naver_daily_ohlcv("005930", count=8)
        dates = list(df.index)
        if not dates:
            raise RuntimeError("거래일 확인 실패")
        now_kst = dt.datetime.now(KST)
        last_str = dates[-1].strftime("%Y%m%d")
        minutes = now_kst.hour * 60 + now_kst.minute
        if last_str == now_kst.strftime("%Y%m%d") and minutes < 15 * 60 + 40:
            if len(dates) >= 2:
                return dates[-2].strftime("%Y%m%d")
        return last_str
    except Exception:
        return get_latest_trading_date()


def get_trading_dates_back(end_date: str, n_days: int = 30) -> List[str]:
    """end_date 기준 과거 영업일 목록(오래된 순)을 반환합니다."""
    try:
        df = _naver_daily_ohlcv("005930", count=int(max(n_days * 2 + 20, 60)))
        dates = [d.strftime("%Y%m%d") for d in df.index if d.strftime("%Y%m%d") <= end_date]
        return dates[-n_days:] if dates else [end_date]
    except Exception:
        return [end_date]


# ---------------------------------------------------------------------------
# 종목 목록 / 종목 코드 해석
# ---------------------------------------------------------------------------

def _naver_market_pages(market: str, pages: int, page_size: int = 100) -> List[Dict[str, Any]]:
    """시가총액 순 종목 목록(네이버). market='KOSPI' | 'KOSDAQ'."""
    out: List[Dict[str, Any]] = []
    for page in range(1, int(pages) + 1):
        url = (
            f"https://m.stock.naver.com/api/stocks/marketValue/{market}"
            f"?page={page}&pageSize={page_size}"
        )
        data = _naver_json(url, timeout=10.0, retries=1)
        stocks = (data or {}).get("stocks") or []
        if not stocks:
            break
        out.extend(stocks)
        if len(stocks) < page_size:
            break
    return out


def _is_common_stock_name(name: str) -> bool:
    """보통주만 남기기(우선주·스팩·리츠 제외)."""
    n = (name or "").strip()
    if not n:
        return False
    if "스팩" in n or "리츠" in n:
        return False
    if re.search(r"우[A-Z]?$", n):  # 삼성전자우, 현대차2우B, SK우C ...
        return False
    return True


def _universe_rows(stocks: List[Dict[str, Any]], market: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for s in stocks:
        if str(s.get("stockEndType") or "") != "stock":
            continue  # ETF/ETN/리츠 등 제외
        name = str(s.get("stockName") or "").strip()
        if not _is_common_stock_name(name):
            continue
        code = str(s.get("itemCode") or "")
        if not re.fullmatch(r"\d{6}", code):
            continue
        mcap_raw = _num(s.get("marketValueRaw"))
        mcap_eok = (
            mcap_raw / 1e8
            if mcap_raw
            else (_eok_from_text(s.get("marketValue")) or 0.0)
        )
        if not mcap_eok:
            continue
        close = _num(s.get("closePriceRaw")) or _num(s.get("closePrice")) or 0.0
        rows.append(
            {
                "code": code,
                "name": name,
                "market": market,
                "close": int(close),
                "mcap_eok": round(float(mcap_eok), 0),
            }
        )
    return rows


def build_ticker_map(trade_date: str) -> pd.DataFrame:
    """KOSPI + KOSDAQ 전 종목 코드, 종목명, 시장 정보를 조회합니다(네이버 시가총액 순 목록)."""
    rows: List[Dict[str, Any]] = []
    seen = set()
    for market in ("KOSPI", "KOSDAQ"):
        try:
            stocks = _naver_market_pages(market, pages=40)
        except Exception:
            continue
        for r in _universe_rows(stocks, market):
            if r["code"] in seen:
                continue
            seen.add(r["code"])
            rows.append({"code": r["code"], "name": r["name"], "market": market})
    return pd.DataFrame(rows)


def resolve_ticker(query: str, trade_date: Optional[str] = None) -> Optional[Dict[str, str]]:
    """종목명 또는 6자리 종목코드로 종목 정보를 찾습니다(네이버 자동완성 검색)."""
    q = (query or "").strip()
    if not q:
        return None

    # 1) 네이버 증권 자동완성 검색 (이름/코드 모두 지원, 해외 IP 정상 동작)
    try:
        url = "https://ac.stock.naver.com/ac?q=" + urllib.parse.quote(q) + "&target=stock"
        data = _naver_json(url, timeout=8.0, retries=1)
        items = [
            it
            for it in ((data or {}).get("items") or [])
            if str(it.get("category") or "") == "stock"
            and re.fullmatch(r"\d{6}", str(it.get("code") or ""))
        ]
        if items:
            q_low = q.lower()
            for it in items:
                if str(it.get("name") or "").strip().lower() == q_low:
                    return {
                        "code": str(it["code"]),
                        "name": str(it.get("name") or "").strip(),
                        "market": _market_from_type_code(it.get("typeCode")),
                    }
            it = items[0]
            return {
                "code": str(it["code"]),
                "name": str(it.get("name") or "").strip(),
                "market": _market_from_type_code(it.get("typeCode")),
            }
    except Exception:
        pass

    # 2) 6자리 코드 직접 조회
    if re.fullmatch(r"\d{6}", q):
        try:
            d = _naver_json(f"https://m.stock.naver.com/api/stock/{q}/basic", timeout=8.0, retries=1)
            name = str((d or {}).get("stockName") or "").strip()
            if name:
                return {"code": q, "name": name, "market": _market_from_basic(d or {})}
        except Exception:
            pass

    # 3) pykrx 폴백(국내 네트워크)
    if krx is not None:
        tdate = trade_date or get_latest_trading_date()
        try:
            if re.fullmatch(r"\d{6}", q):
                name = krx.get_market_ticker_name(q)
                if name:
                    kospi_set = set(krx.get_market_ticker_list(tdate, market="KOSPI"))
                    return {
                        "code": q,
                        "name": name,
                        "market": "KOSPI" if q in kospi_set else "KOSDAQ",
                    }
            q_low = q.lower()
            for market in ("KOSPI", "KOSDAQ"):
                try:
                    tickers = krx.get_market_ticker_list(tdate, market=market)
                except Exception:
                    continue
                exact = partial = None
                for t in tickers:
                    try:
                        nm = krx.get_market_ticker_name(t)
                    except Exception:
                        continue
                    if nm.lower() == q_low:
                        exact = {"code": t, "name": nm, "market": market}
                        break
                    if partial is None and q_low in nm.lower():
                        partial = {"code": t, "name": nm, "market": market}
                if exact:
                    return exact
                if partial:
                    return partial
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# 업종(테마) 분류 - 네이버 업종 코드 -> 업종명
# ---------------------------------------------------------------------------

_industry_names: Dict[str, str] = {}
_sector_cache: Dict[str, str] = {}
_sector_cache_loaded = False
_sector_lock = threading.Lock()


def _load_sector_cache() -> None:
    global _sector_cache_loaded
    if _sector_cache_loaded:
        return
    with _sector_lock:
        if _sector_cache_loaded:
            return
        try:
            with open(CACHE_DIR / "sector_map.json", "r", encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, dict):
                _sector_cache.update({str(k): str(v) for k, v in cached.items()})
        except Exception:
            pass
        _sector_cache_loaded = True


def _save_sector_cache() -> None:
    try:
        with open(CACHE_DIR / "sector_map.json", "w", encoding="utf-8") as f:
            json.dump(_sector_cache, f, ensure_ascii=False)
    except Exception:
        pass


def _naver_industry_names() -> Dict[str, str]:
    """네이버 업종 번호 -> 업종명 맵."""
    global _industry_names
    if _industry_names:
        return _industry_names
    names: Dict[str, str] = {}
    try:
        with open(CACHE_DIR / "industry_names.json", "r", encoding="utf-8") as f:
            cached = json.load(f)
        if isinstance(cached, dict) and cached:
            names = {str(k): str(v) for k, v in cached.items()}
    except Exception:
        names = {}
    if not names:
        try:
            for page in (1, 2):
                data = _naver_json(
                    f"https://m.stock.naver.com/api/stocks/industry?page={page}&pageSize=100",
                    timeout=8.0,
                    retries=1,
                )
                groups = (data or {}).get("groups") or []
                for g in groups:
                    names[str(g.get("no"))] = str(g.get("name") or "").strip()
                if len(groups) < 100:
                    break
            if names:
                with open(CACHE_DIR / "industry_names.json", "w", encoding="utf-8") as f:
                    json.dump(names, f, ensure_ascii=False)
        except Exception:
            pass
    _industry_names = {k: v for k, v in names.items() if v}
    return _industry_names


def _naver_sector_of(code: str) -> Optional[str]:
    """종목의 네이버 업종명(테마) 조회."""
    _load_sector_cache()
    cached = _sector_cache.get(code)
    if cached:
        return cached
    try:
        d = _naver_json(
            f"https://m.stock.naver.com/api/stock/{code}/integration", timeout=8.0, retries=1
        )
        ind_no = str((d or {}).get("industryCode") or "")
        name = _naver_industry_names().get(ind_no)
        if name:
            _sector_cache[code] = name
            return name
    except Exception:
        return None
    return None


def _build_sector_map(codes: List[str], max_workers: int = 8) -> Dict[str, str]:
    """여러 종목의 업종명을 병렬 조회(로컬 캐시 우선)."""
    _load_sector_cache()
    missing = [c for c in dict.fromkeys(codes) if c and c not in _sector_cache]
    out: Dict[str, str] = {}
    if missing:
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(missing)))) as ex:
            futures = {ex.submit(_naver_sector_of, c): c for c in missing}
            new = 0
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    if fut.result():
                        new += 1
                except Exception:
                    continue
        if new:
            _save_sector_cache()
    for c in codes:
        name = _sector_cache.get(c)
        if name:
            out[c] = name
    return out


def _get_sector_map(trade_date: str) -> Dict[str, str]:
    """(호환용) 로컬에 캐시된 종목코드 -> 업종명 맵."""
    _load_sector_cache()
    return dict(_sector_cache)


# ---------------------------------------------------------------------------
# 테마 스캔
# ---------------------------------------------------------------------------

def _scan_metrics(code: str, trade_date: str, bar_count: int = 40) -> Optional[Dict[str, Any]]:
    """종목 1개: 5일 수익률·거래량 배수·상승일 계산."""
    df = _naver_daily_ohlcv(code, count=bar_count)
    df = df[df.index.strftime("%Y%m%d") <= trade_date]
    if len(df) < 6:
        return None

    closes = df["종가"].astype(float)
    if closes.iloc[-1] <= 0 or closes.iloc[0] <= 0:
        return None

    recent = closes.tail(6)
    ret_5d = float((recent.iloc[-1] / recent.iloc[0] - 1.0) * 100.0)
    up_days = int((recent.diff().dropna() > 0).sum())

    vols = df["거래량"].astype(float)
    today_vol = float(vols.iloc[-1])
    hist = vols.iloc[-21:-1]
    avg20 = float(hist.mean()) if len(hist) > 0 else 0.0
    vol_mult = float(today_vol / avg20) if avg20 > 0 else 0.0

    last_close = float(closes.iloc[-1])
    trade_val_eok = float(last_close * today_vol / 1e8)

    return {
        "close": int(round(last_close)),
        "ret_5d": round(ret_5d, 2),
        "vol_mult": round(vol_mult, 2),
        "up_days": up_days,
        "trade_val_eok": round(trade_val_eok, 1),
    }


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
    네이버 금융 데이터로 최근 5거래일 수급 급등 후보를 스캔하고 업종(테마)별로 묶어 반환합니다.

    기준일은 '마지막으로 마감된 거래일'입니다(장중에 돌려도 당일 미완성 봉으로 왜곡되지 않게).
    """
    try:
        max_stocks = int(max_stocks)
    except (TypeError, ValueError):
        max_stocks = 600
    max_stocks = int(max(50, min(max_stocks, 2400)))

    trade_date = _completed_trade_date()
    cache_file = CACHE_DIR / f"scan_naver_{trade_date}_{max_stocks}.json"

    raw_rows: List[Dict[str, Any]] = []
    cache_used = False
    failures = 0

    if not ignore_cache and cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached = json.load(f)
            raw_rows = cached.get("rows") or []
            cache_used = bool(raw_rows)
        except Exception:
            raw_rows = []

    if not raw_rows:
        if progress_callback:
            progress_callback(
                0.05, f"네이버 금융 시가총액 상위 종목 목록 조회 중... (기준일 {trade_date})"
            )

        pages = int(math.ceil(max_stocks / 100.0)) + 1
        universe: List[Dict[str, Any]] = []
        seen = set()
        for market in ("KOSPI", "KOSDAQ"):
            try:
                stocks = _naver_market_pages(market, pages=pages)
            except Exception:
                stocks = []
            for row in _universe_rows(stocks, market):
                if row["code"] in seen:
                    continue
                seen.add(row["code"])
                universe.append(row)

        if not universe:
            raise RuntimeError(
                "네이버 금융에서 시가총액 데이터를 불러오지 못했습니다. 네트워크 상태를 확인하세요."
            )

        universe.sort(key=lambda r: r["mcap_eok"], reverse=True)
        universe = universe[:max_stocks]

        total = len(universe)
        rows: List[Dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=16) as ex:
            futures = {
                ex.submit(_scan_metrics, u["code"], trade_date): u for u in universe
            }
            done = 0
            step = max(1, total // 20)
            for fut in as_completed(futures):
                u = futures[fut]
                done += 1
                if progress_callback and (done % step == 0 or done == total):
                    pct = 0.10 + 0.70 * (done / total)
                    progress_callback(
                        pct, f"네이버 일봉 스캔 중... ({done}/{total}종목 · 기준일 {trade_date})"
                    )
                try:
                    metrics = fut.result()
                except Exception:
                    failures += 1
                    continue
                if not metrics:
                    continue
                rows.append(
                    {
                        "code": u["code"],
                        "name": u["name"],
                        "market": u["market"],
                        "sector": None,
                        "close": metrics["close"],
                        "ret_5d": metrics["ret_5d"],
                        "vol_mult": metrics["vol_mult"],
                        "up_days": metrics["up_days"],
                        "mcap_eok": u["mcap_eok"],
                        "trade_val_eok": metrics["trade_val_eok"],
                    }
                )

        # 필터 → 살아남은 후보만 업종(테마) 조회
        passed = [
            r
            for r in rows
            if r["ret_5d"] >= min_return_5d
            and r["vol_mult"] >= min_vol_mult
            and r["up_days"] >= min_up_days
            and r["mcap_eok"] >= min_mcap_eok
        ]
        if passed:
            if progress_callback:
                progress_callback(0.85, f"후보 {len(passed)}종목 업종(테마) 매핑 중...")
            sector_map = _build_sector_map([r["code"] for r in passed])
            for r in passed:
                r["sector"] = sector_map.get(r["code"]) or "기타 업종"

        raw_rows = rows
        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(
                    {"trade_date": trade_date, "rows": raw_rows}, f, ensure_ascii=False
                )
        except Exception:
            pass

    if progress_callback:
        progress_callback(0.9, "수급·거래량 배수·상승일 계산 및 테마 그룹핑 중...")

    # 필터 적용
    filtered = [
        r
        for r in raw_rows
        if r["ret_5d"] >= min_return_5d
        and r["vol_mult"] >= min_vol_mult
        and r["up_days"] >= min_up_days
        and r["mcap_eok"] >= min_mcap_eok
    ]
    if filtered and any(not r.get("sector") for r in filtered):
        sector_map = _build_sector_map([r["code"] for r in filtered if not r.get("sector")])
        for r in filtered:
            if not r.get("sector"):
                r["sector"] = sector_map.get(r["code"]) or "기타 업종"

    # 업종(테마)별 그룹핑
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for item in filtered:
        grouped.setdefault(item.get("sector") or "기타 업종", []).append(item)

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
        "cache_used": cache_used,
        "source": NAVER_DATA_SOURCE,
        "failed_requests": failures,
    }
    if progress_callback:
        progress_callback(1.0, "스캔 완료")
    return themes, meta


# ---------------------------------------------------------------------------
# 뉴스 / DART
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# 네이버 금융 연간 재무 (OpenDART 키가 없거나 실패할 때의 폴백)
# ---------------------------------------------------------------------------

NAVER_FINANCE_ANNUAL_URL = "https://m.stock.naver.com/api/stock/{code}/finance/annual"

# 네이버 재무제표 행 제목 별칭(회사에 따라 표기가 다름)
_NAVER_FIN_ALIASES: Dict[str, Tuple[str, ...]] = {
    "매출액": ("매출액", "수익(매출액)", "영업수익", "매출"),
    "영업이익": ("영업이익",),
    "당기순이익": ("당기순이익", "당기순손익"),
    "영업이익률": ("영업이익률",),
    "부채비율": ("부채비율",),
}


def _naver_annual_financials(code: str) -> Dict[str, Any]:
    """
    네이버 금융 연간 재무제표(finance/annual)에서 최신 '확정' 연간 실적을 가져와
    ai_analyzer 가 기대하는 단위(원, KRW)와 키로 변환합니다.

    응답 구조: financeInfo.trTitleList(기간 목록) + financeInfo.rowList(항목별 값)
    금액 값은 '억원' 단위 문자열("3,336,059" = 3조 3,360억원)이므로 1e8 을 곱해 원 단위로 맞춥니다.
    예상치(isConsensus == "Y")는 쓰지 않고, 확정 실적 중 매출액이 있는 최신 기간을 씁니다.
    """
    try:
        data = _naver_json(NAVER_FINANCE_ANNUAL_URL.format(code=code), timeout=10.0, retries=2)
    except Exception:
        return {}

    info = (data or {}).get("financeInfo") or {}
    periods = info.get("trTitleList") or []
    rows: Dict[str, Dict[str, Any]] = {}
    for row in info.get("rowList") or []:
        title = str(row.get("title") or "").strip()
        cols = row.get("columns") or {}
        rows[title] = {str(k): (v or {}).get("value") for k, v in cols.items()}

    def cell(name: str, key: str) -> Optional[float]:
        for alias in _NAVER_FIN_ALIASES.get(name, (name,)):
            if alias in rows:
                val = _num(rows[alias].get(key))
                if val is not None:
                    return val
        return None

    # 확정 실적(예상치 제외) 기간만 모아 최신순으로, 매출액이 있는 첫 기간을 선택
    actual: List[Tuple[str, str]] = [
        (str(p.get("key") or ""), str(p.get("title") or p.get("key") or ""))
        for p in periods
        if str(p.get("isConsensus") or "N").upper() != "Y" and str(p.get("key") or "")
    ]
    actual.sort(key=lambda x: x[0])

    picked: Optional[Tuple[str, str]] = None
    for key, title in reversed(actual):
        if cell("매출액", key) is not None:
            picked = (key, title)
            break
    if not picked:
        return {}

    key, title = picked
    rev_eok = cell("매출액", key)
    op_eok = cell("영업이익", key)
    net_eok = cell("당기순이익", key)

    financials: Dict[str, Any] = {"source": "네이버 금융 연간 재무제표"}
    if rev_eok is not None:
        financials["매출액"] = int(round(rev_eok * 1e8))
    if op_eok is not None:
        financials["영업이익"] = int(round(op_eok * 1e8))
    if net_eok is not None:
        financials["당기순이익"] = int(round(net_eok * 1e8))

    period = title.strip().rstrip(".").strip() or key
    financials["period"] = f"{period} (연결)"

    op_margin = cell("영업이익률", key)
    if op_margin is None and op_eok is not None and rev_eok:
        op_margin = op_eok / rev_eok * 100.0
    if op_margin is not None:
        financials["op_margin"] = round(float(op_margin), 2)

    debt_ratio = cell("부채비율", key)
    if debt_ratio is not None:
        financials["debt_ratio"] = round(float(debt_ratio), 2)

    return financials


def fetch_dart_info(
    code: str, dart_api_key: str
) -> Tuple[List[Dict[str, str]], Dict[str, Any]]:
    """
    최근 3개월 공시와 재무 요약을 조회합니다.

    재무(financials)는 OpenDART API 키가 있으면 OpenDART 를 우선 사용하고,
    키가 없거나 OpenDART 조회가 실패하면 네이버 금융 연간 실적(finance/annual)으로 채웁니다.
    """
    disclosures: List[Dict[str, str]] = []
    financials: Dict[str, Any] = {}

    if dart_api_key and OpenDartReader is not None:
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
                                financials["source"] = "OpenDART"
                                if financials.get("자본총계"):
                                    financials["debt_ratio"] = round(
                                        financials.get("부채총계", 0) / financials["자본총계"] * 100.0, 2
                                    )
                                if financials.get("매출액"):
                                    financials["op_margin"] = round(
                                        financials.get("영업이익", 0) / financials["매출액"] * 100.0, 2
                                    )
                                break
                    except Exception:
                        continue
                if financials.get("매출액"):
                    break
        except Exception:
            pass

    # OpenDART 키가 없거나 실적을 못 받았으면 네이버 금융 연간 실적으로 폴백
    if not financials.get("매출액"):
        financials = _naver_annual_financials(code) or financials

    return disclosures, financials


# ---------------------------------------------------------------------------
# 단일 종목 상세 데이터
# ---------------------------------------------------------------------------

def _fetch_investor_flow(
    code: str, days: int = 20
) -> Tuple[pd.DataFrame, int, int, int]:
    """최근 일별 외국인/기관/개인 순매수를 '순매수 수량 x 종가'로 금액 환산해 집계."""
    try:
        data = _naver_json(
            f"https://m.stock.naver.com/api/stock/{code}/trend?page=1&pageSize={int(days)}",
            timeout=8.0,
            retries=1,
        )
    except Exception:
        return pd.DataFrame(), 0, 0, 0

    rows: List[Tuple[dt.datetime, float, float, float]] = []
    for r in data or []:
        biz = str(r.get("bizdate") or "")
        try:
            day = dt.datetime.strptime(biz, "%Y%m%d")
        except ValueError:
            continue
        close = _num(r.get("closePrice")) or 0.0
        f_q = _num(r.get("foreignerPureBuyQuant")) or 0.0
        i_q = _num(r.get("organPureBuyQuant")) or 0.0
        p_q = _num(r.get("individualPureBuyQuant")) or 0.0
        rows.append((day, f_q * close, i_q * close, p_q * close))

    if not rows:
        return pd.DataFrame(), 0, 0, 0

    rows.sort(key=lambda x: x[0])
    df = pd.DataFrame(
        {
            "외국인합계": [r[1] for r in rows],
            "기관합계": [r[2] for r in rows],
            "개인": [r[3] for r in rows],
        },
        index=pd.DatetimeIndex([r[0] for r in rows], name="날짜"),
    )
    df = df.tail(int(days))
    return (
        df,
        int(df["외국인합계"].sum()),
        int(df["기관합계"].sum()),
        int(df["개인"].sum()),
    )


def fetch_stock_full_data(query: str, dart_api_key: str = "") -> Dict[str, Any]:
    """
    단일 종목의 시세·차트·밸류에이션·외국인/기관 수급·뉴스·(선택)DART 정보를 수집합니다.
    기본 데이터 소스는 네이버 금융(해외 IP에서도 동작)입니다.
    """
    trade_date = get_latest_trading_date()
    info = resolve_ticker(query, trade_date=trade_date)
    if not info:
        raise ValueError(f"'{query}'에 해당하는 KOSPI/KOSDAQ 종목을 찾을 수 없습니다.")

    code = info["code"]
    name = info["name"]
    market = info["market"]

    # 1. 1년 OHLCV
    ohlcv = _fetch_ohlcv(code, count=320)
    ohlcv = ohlcv[ohlcv.index.strftime("%Y%m%d") <= trade_date].copy()
    if ohlcv.empty:
        raise RuntimeError(f"{name}({code}) 시세 데이터를 불러오지 못했습니다.")

    ohlcv["MA5"] = ohlcv["종가"].rolling(5).mean()
    ohlcv["MA20"] = ohlcv["종가"].rolling(20).mean()
    ohlcv["MA60"] = ohlcv["종가"].rolling(60).mean()

    end_ts = ohlcv.index[-1]
    year_window = ohlcv[ohlcv.index > (end_ts - pd.Timedelta(days=365))]

    last_close = int(ohlcv["종가"].iloc[-1])
    high_52w = int(year_window["고가"].max()) if not year_window.empty else last_close
    low_52w = int(year_window["저가"].min()) if not year_window.empty else last_close
    pct_of_high = round(last_close / high_52w * 100.0, 1) if high_52w > 0 else 0.0
    from_high_pct = round((last_close / high_52w - 1.0) * 100.0, 1) if high_52w > 0 else 0.0

    # 최근 5일 수익률 & 20일 거래량 배수
    ret_5d = (
        round((ohlcv["종가"].iloc[-1] / ohlcv["종가"].iloc[-6] - 1.0) * 100.0, 2)
        if len(ohlcv) >= 6
        else 0.0
    )
    vol_today = float(ohlcv["거래량"].iloc[-1])
    vol_avg20 = (
        float(ohlcv["거래량"].iloc[-21:-1].mean())
        if len(ohlcv) >= 21
        else float(ohlcv["거래량"].mean())
    )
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

    # 2. 시가총액 & 밸류에이션 & 업종 & 52주 고저 (네이버 종합 정보)
    mcap_eok = 0.0
    per = pbr = div_yield = 0.0
    foreign_ratio: Optional[float] = None
    sector = "미분류"
    try:
        integ = _naver_json(
            f"https://m.stock.naver.com/api/stock/{code}/integration", timeout=10.0, retries=2
        )
        infos = {
            str(row.get("code")): row.get("value")
            for row in ((integ or {}).get("totalInfos") or [])
        }
        mcap_eok = round(_eok_from_text(infos.get("marketValue")) or 0.0, 0)
        per = round(_num(infos.get("per")) or 0.0, 2)
        pbr = round(_num(infos.get("pbr")) or 0.0, 2)
        div_yield = round(_num(infos.get("dividendYieldRatio")) or 0.0, 2)
        fr = _num(infos.get("foreignRate"))
        foreign_ratio = round(fr, 2) if fr is not None else None
        if not high_52w or high_52w <= 0:
            high_52w = int(_num(infos.get("highPriceOf52Weeks")) or last_close)
        if not low_52w or low_52w <= 0:
            low_52w = int(_num(infos.get("lowPriceOf52Weeks")) or last_close)

        ind_no = str((integ or {}).get("industryCode") or "")
        ind_name = _naver_industry_names().get(ind_no)
        if ind_name:
            sector = ind_name
            _sector_cache[code] = ind_name
            _save_sector_cache()
        if not name:
            name = str((integ or {}).get("stockName") or name)
    except Exception:
        # 종합 정보가 실패해도 시세 기반 분석은 계속 진행
        if not sector:
            sector = "미분류"

    # 3. 외국인·기관 순매수 (최근 20거래일)
    flow_df, foreign_20d_val, inst_20d_val, indiv_20d_val = _fetch_investor_flow(code, days=20)

    # 4. 뉴스 및 DART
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
