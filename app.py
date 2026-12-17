from __future__ import annotations

import os
from typing import List

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

from ai_analyzer import generate_analysis_report
from data_fetcher import fetch_stock_full_data, scan_theme_candidates

load_dotenv()


def _get_secret(key: str) -> str:
    try:
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return os.getenv(key, "")

st.set_page_config(
    page_title="종목 검색기 · THEME SCANNER · ANALYST",
    page_icon="📈",
    layout="wide",
)

# =============================================================================
# 유튜브 영상 UI 스타일 (Brutalist Editorial Trading Terminal)
# =============================================================================
st.markdown(
    """
    <style>
    .stApp { background-color: #f3f1eb; color: #111111; }
    .ts-header {
        background: #ffffff;
        border: 2px solid #111111;
        box-shadow: 4px 4px 0px #111111;
        padding: 16px 22px;
        margin-bottom: 14px;
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        align-items: center;
        gap: 12px;
    }
    .ts-title { font-size: 28px; font-weight: 900; margin: 0; line-height: 1.1; }
    .ts-sub { font-size: 11px; font-weight: 700; color: #666; letter-spacing: 0.14em; margin-left: 8px; }
    .ts-badge {
        display: inline-block;
        background: #facc15;
        border: 1px solid #111111;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 800;
        margin-left: 4px;
    }
    .ts-banner-olive {
        background: #8f821e;
        color: #ffffff;
        border: 2px solid #111111;
        padding: 8px 16px;
        font-weight: 900;
        font-size: 17px;
        margin-bottom: 10px;
    }
    .ts-banner-rose {
        background: #b85d5d;
        color: #ffffff;
        border: 2px solid #111111;
        padding: 8px 16px;
        font-weight: 900;
        font-size: 17px;
        margin-bottom: 10px;
    }
    .ts-card {
        background: #ffffff;
        border: 2px solid #111111;
        box-shadow: 3px 3px 0px #111111;
        padding: 14px 18px;
        margin-bottom: 14px;
    }
    .ts-step-title {
        background: #f3f1eb;
        border-left: 5px solid #111111;
        padding: 6px 12px;
        font-weight: 900;
        font-size: 14px;
        margin: 12px 0 8px 0;
    }
    .ts-verdict {
        display: inline-block;
        border: 2px solid #111111;
        padding: 3px 12px;
        font-weight: 900;
        font-size: 14px;
    }
    .v-buy { background: #dc2626; color: #ffffff; }
    .v-split { background: #facc15; color: #111111; }
    .v-hold { background: #e5e7eb; color: #111111; }
    .v-pass { background: #1f2937; color: #ffffff; }
    /* 모바일 화면 최적화 */
    @media (max-width: 640px) {
        .block-container { padding: 0.75rem 0.65rem 2rem 0.65rem !important; }
        .ts-header { padding: 12px 14px; flex-direction: column; align-items: flex-start; box-shadow: 3px 3px 0px #111111; }
        .ts-title { font-size: 22px; }
        .ts-sub { display: block; margin-left: 0; margin-top: 2px; font-size: 10px; }
        .ts-badge { font-size: 10px; padding: 2px 6px; margin-left: 0; margin-right: 4px; }
        .ts-banner-olive, .ts-banner-rose { font-size: 15px; padding: 7px 12px; }
        .ts-step-title { font-size: 13px; padding: 5px 10px; }
        .stButton > button { min-height: 46px !important; font-weight: 800 !important; font-size: 15px !important; }
        button[data-baseweb="tab"] { font-size: 12px !important; padding: 8px 6px !important; }
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def verdict_class(v: str) -> str:
    if "즉시" in v:
        return "v-buy"
    if "분할" in v:
        return "v-split"
    if "관망" in v:
        return "v-hold"
    return "v-pass"


# =============================================================================
# 사이드바: API 설정 (선택)
# =============================================================================
with st.sidebar:
    st.markdown("### ⚙️ 실데이터 · AI 엔진 설정")
    st.caption("API 키가 없어도 KRX 실제 시세·수급·뉴스로 규칙 기반 7단계 분석이 즉시 작동합니다.")

    dart_key = st.text_input(
        "OpenDART API Key (재무·공시용)",
        value=_get_secret("OPENDART_API_KEY"),
        type="password",
        help="금융감독원 OpenDART 무료 키를 넣으면 매출·영업이익·부채비율·최근 3개월 공시가 자동 연동됩니다.",
    )

    ai_provider = st.selectbox(
        "AI 분석 엔진",
        ["자동(규칙 기반)", "Gemini", "OpenAI", "Claude"],
        index=0,
    )

    default_ai_key = ""
    if ai_provider == "Gemini":
        default_ai_key = _get_secret("GEMINI_API_KEY")
    elif ai_provider == "OpenAI":
        default_ai_key = _get_secret("OPENAI_API_KEY")
    elif ai_provider == "Claude":
        default_ai_key = _get_secret("ANTHROPIC_API_KEY")

    ai_key = ""
    if ai_provider != "자동(규칙 기반)":
        ai_key = st.text_input(
            f"{ai_provider} API Key",
            value=default_ai_key,
            type="password",
        )

    st.divider()
    st.caption("※ 본 프로그램은 정보 조회 및 분석 보조 도구이며 투자 권유나 매매 추천이 아닙니다.")


# =============================================================================
# 헤더
# =============================================================================
st.markdown(
    """
    <div class="ts-header">
        <div>
            <span class="ts-title">종목 검색기</span>
            <span class="ts-sub">THEME SCANNER · ANALYST (REAL KRX DATA)</span>
        </div>
        <div style="text-align:right;">
            <div style="margin-bottom:4px;">
                <span style="font-size:10px;font-weight:800;color:#666;">ENGINE</span>
                <span class="ts-badge">OpenAI</span>
                <span class="ts-badge">Claude</span>
                <span class="ts-badge">Gemini</span>
            </div>
            <div>
                <span style="font-size:10px;font-weight:800;color:#666;">DATA</span>
                <span class="ts-badge">KRX(pykrx)</span>
                <span class="ts-badge">DART</span>
                <span class="ts-badge">Google News</span>
            </div>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# 상태 초기화
if "scan_themes" not in st.session_state:
    st.session_state["scan_themes"] = []
if "scan_meta" not in st.session_state:
    st.session_state["scan_meta"] = None
if "selected_stocks" not in st.session_state:
    st.session_state["selected_stocks"] = "클래시스"

tab1, tab2 = st.tabs(["STEP 1 · 수급 테마 검색", "STEP 2 · 종목 분석"])

# =============================================================================
# STEP 1 · 수급 테마 검색
# =============================================================================
with tab1:
    st.markdown('<div class="ts-banner-olive">수급 테마 검색</div>', unsafe_allow_html=True)

    with st.container(border=True):
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            min_ret = st.slider("5일 누적 하한 (%)", 5, 40, 15, 1)
        with c2:
            min_vol = st.slider("거래량 배수 (x)", 1.0, 5.0, 2.0, 0.1)
        with c3:
            min_up = st.slider("상승일 하한 (일)", 1, 5, 3, 1)
        with c4:
            min_mcap = st.slider("시총 하한 (억원)", 100, 10000, 1000, 100)

        c5, c6 = st.columns([2, 1])
        with c5:
            max_stocks = st.slider("분석 종목수 (시가총액 상위)", 100, 2000, 600, 100)
        with c6:
            st.write("")
            ignore_cache = st.checkbox("캐시 무시(강제 재스캔)", value=False)

        run_scan_btn = st.button("검색", type="primary", use_container_width=True)

    if run_scan_btn:
        prog = st.progress(0.0, text="KRX 실데이터 스캔 준비 중...")

        def _cb(pct: float, msg: str) -> None:
            prog.progress(min(max(pct, 0.0), 1.0), text=msg)

        try:
            themes, meta = scan_theme_candidates(
                min_return_5d=min_ret,
                min_vol_mult=min_vol,
                min_up_days=min_up,
                min_mcap_eok=min_mcap,
                max_stocks=max_stocks,
                ignore_cache=ignore_cache,
                progress_callback=_cb,
            )
            st.session_state["scan_themes"] = themes
            st.session_state["scan_meta"] = meta
            prog.empty()
        except Exception as exc:
            prog.empty()
            st.error(f"스캔 중 오류가 발생했습니다: {exc}")

    meta = st.session_state["scan_meta"]
    themes = st.session_state["scan_themes"]
    if meta:
        col_a, col_b = st.columns([3, 1])
        with col_a:
            st.markdown(
                f"**후보 {meta['total_candidates']}개 · 테마 {meta['total_themes']}개** "
                f"(기준일: `{meta['trade_date']}` · 스캔 {meta['total_scanned']}종목)"
            )
        with col_b:
            export_rows = []
            for t in themes:
                for s in t["stocks"]:
                    export_rows.append(
                        {
                            "테마/업종": t["name"],
                            "종목명": s["name"],
                            "코드": s["code"],
                            "시장": s["market"],
                            "구분": s["role"],
                            "현재가": s["close"],
                            "5일누적(%)": s["ret_5d"],
                            "거래량배수": s["vol_mult"],
                            "상승일": s["up_days"],
                            "거래대금(억)": s["trade_val_eok"],
                            "시총(억)": s["mcap_eok"],
                        }
                    )
            if export_rows:
                csv_bytes = pd.DataFrame(export_rows).to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    "CSV 저장",
                    data=csv_bytes,
                    file_name=f"theme_scan_{meta['trade_date']}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

        if not themes:
            st.info("조건을 만족하는 급등 수급 종목이 없습니다. 슬라이더 기준을 완화해 다시 검색해 보세요.")
        else:
            for t in themes:
                with st.container(border=True):
                    st.markdown(
                        f"#### [{t['name']}] &nbsp;&nbsp;"
                        f"<span style='font-size:13px;color:#555;'>"
                        f"5일 누적 <b style='color:#dc2626;'>+{t['max_ret']:.1f}%</b> · "
                        f"급등 {t['surge_count']} · 관련주 {len(t['stocks'])}</span>",
                        unsafe_allow_html=True,
                    )
                    df_show = pd.DataFrame(
                        [
                            {
                                "구분": s["role"],
                                "종목명": s["name"],
                                "코드": s["code"],
                                "시장": s["market"],
                                "현재가": f"{s['close']:,}원",
                                "5일누적": f"+{s['ret_5d']:.1f}%",
                                "거래량배수": f"{s['vol_mult']:.1f}x",
                                "상승일": f"{s['up_days']}일",
                                "사유": s["reason"],
                            }
                            for s in t["stocks"]
                        ]
                    )
                    st.dataframe(df_show, use_container_width=True, hide_index=True)

# =============================================================================
# STEP 2 · 종목 분석
# =============================================================================
with tab2:
    st.markdown('<div class="ts-banner-rose">종목 분석</div>', unsafe_allow_html=True)

    with st.container(border=True):
        raw_input = st.text_area(
            "분석할 종목명 또는 6자리 코드 (쉼표/줄바꿈으로 복수 입력 가능)",
            value=st.session_state["selected_stocks"],
            height=80,
            placeholder="예: 클래시스, SK이노베이션, 005930",
        )
        run_analyze_btn = st.button("분석하기", type="primary")

    if run_analyze_btn:
        names: List[str] = [
            x.strip()
            for x in raw_input.replace("\n", ",").split(",")
            if x.strip()
        ][:5]
        if not names:
            st.warning("분석할 종목명을 입력해 주세요.")
        else:
            st.session_state["selected_stocks"] = raw_input
            status = st.status("실데이터 수집 및 7단계 분석 진행 중...", expanded=True)

            for idx, q in enumerate(names, start=1):
                status.write(f"({idx}/{len(names)}) **{q}** KRX·수급·뉴스·DART 조회 중...")
                try:
                    stock_data = fetch_stock_full_data(q, dart_api_key=dart_key)
                    report = generate_analysis_report(
                        stock_data, provider=ai_provider, api_key=ai_key
                    )
                except Exception as exc:
                    st.error(f"**{q}** 분석 실패: {exc}")
                    continue

                with st.container(border=True):
                    st.markdown(
                        f"### {stock_data['name']} "
                        f"<span style='font-size:13px;color:#666;'>"
                        f"{stock_data['code']} · {stock_data['market']} | "
                        f"기준일: {stock_data['trade_date']} | 엔진: {report.get('engine', '')}"
                        f"</span>",
                        unsafe_allow_html=True,
                    )

                    # 1단계
                    st.markdown('<div class="ts-step-title">1단계. 종목 기본 정보</div>', unsafe_allow_html=True)
                    for b in report["step1"]["bullets"]:
                        st.markdown(f"- {b}")
                    st.info(f"**한 줄 해석:** {report['step1']['summary']}")

                    # 2단계
                    st.markdown('<div class="ts-step-title">2단계. 최근 공시 및 재료 분석</div>', unsafe_allow_html=True)
                    for b in report["step2"]["bullets"]:
                        st.markdown(f"- {b}")
                    st.info(f"**한 줄 해석:** {report['step2']['summary']}")

                    # 3단계
                    st.markdown('<div class="ts-step-title">3단계. 엮인 테마 및 동종업계 흐름</div>', unsafe_allow_html=True)
                    for b in report["step3"]["bullets"]:
                        st.markdown(f"- {b}")
                    st.info(f"**한 줄 해석:** {report['step3']['summary']}")

                    # 4단계 + 수급 차트
                    st.markdown('<div class="ts-step-title">4단계. 외국인·기관 수급</div>', unsafe_allow_html=True)
                    c_left, c_right = st.columns([1, 1])
                    with c_left:
                        for b in report["step4"]["bullets"]:
                            st.markdown(f"- {b}")
                    with c_right:
                        fig_flow = go.Figure(
                            data=[
                                go.Bar(
                                    x=["외국인 20일", "기관 20일", "개인 20일"],
                                    y=[
                                        stock_data["foreign_20d_val_eok"],
                                        stock_data["inst_20d_val_eok"],
                                        stock_data["indiv_20d_val_eok"],
                                    ],
                                    marker_color=[
                                        "#dc2626" if v >= 0 else "#2563eb"
                                        for v in (
                                            stock_data["foreign_20d_val_eok"],
                                            stock_data["inst_20d_val_eok"],
                                            stock_data["indiv_20d_val_eok"],
                                        )
                                    ],
                                )
                            ]
                        )
                        fig_flow.update_layout(
                            height=220,
                            margin=dict(l=10, r=10, t=20, b=10),
                            yaxis_title="순매수(억원)",
                            paper_bgcolor="white",
                            plot_bgcolor="#faf9f6",
                        )
                        st.plotly_chart(fig_flow, use_container_width=True)
                    st.info(f"**한 줄 해석:** {report['step4']['summary']}")

                    # 5단계 + 캔들/이평선 차트
                    st.markdown('<div class="ts-step-title">5단계. 차트상 현재 위치</div>', unsafe_allow_html=True)
                    for b in report["step5"]["bullets"]:
                        st.markdown(f"- {b}")

                    ohlcv = stock_data["ohlcv"].tail(90)
                    fig_price = go.Figure()
                    fig_price.add_trace(
                        go.Candlestick(
                            x=ohlcv.index,
                            open=ohlcv["시가"],
                            high=ohlcv["고가"],
                            low=ohlcv["저가"],
                            close=ohlcv["종가"],
                            name="주가",
                            increasing_line_color="#dc2626",
                            decreasing_line_color="#2563eb",
                        )
                    )
                    fig_price.add_trace(go.Scatter(x=ohlcv.index, y=ohlcv["MA20"], name="20일선", line=dict(color="#f59e0b", width=1.5)))
                    fig_price.add_trace(go.Scatter(x=ohlcv.index, y=ohlcv["MA60"], name="60일선", line=dict(color="#111111", width=1.5)))
                    fig_price.update_layout(
                        height=320,
                        margin=dict(l=10, r=10, t=20, b=10),
                        xaxis_rangeslider_visible=False,
                        paper_bgcolor="white",
                        plot_bgcolor="#faf9f6",
                    )
                    st.plotly_chart(fig_price, use_container_width=True)
                    st.info(f"**한 줄 해석:** {report['step5']['summary']}")

                    # 6단계
                    st.markdown('<div class="ts-step-title">6단계. 리스크 요인</div>', unsafe_allow_html=True)
                    st.markdown(f"- **단기 리스크:** {report['step6']['short_risk']}")
                    st.markdown(f"- **중기 리스크:** {report['step6']['mid_risk']}")

                    # 7단계
                    st.markdown('<div class="ts-step-title" style="background:#111111;color:#fff;border-left:5px solid #dc2626;">7단계. 최종 판단</div>', unsafe_allow_html=True)
                    s_col, m_col = st.columns(2)
                    with s_col:
                        sv = report["step7"]["short_verdict"]
                        st.markdown(
                            f"**단기·스윙 관점 (향후 1~4주)** &nbsp;"
                            f"<span class='ts-verdict {verdict_class(sv)}'>{sv}</span>",
                            unsafe_allow_html=True,
                        )
                        for idx_r, r_txt in enumerate(report["step7"]["short_reasons"], 1):
                            st.markdown(f"{idx_r}. {r_txt}")
                        st.caption(f"예상 시나리오: {report['step7']['short_scenario']}")

                    with m_col:
                        mv = report["step7"]["mid_verdict"]
                        st.markdown(
                            f"**중장기 관점 (향후 3~12개월)** &nbsp;"
                            f"<span class='ts-verdict {verdict_class(mv)}'>{mv}</span>",
                            unsafe_allow_html=True,
                        )
                        for idx_r, r_txt in enumerate(report["step7"]["mid_reasons"], 1):
                            st.markdown(f"{idx_r}. {r_txt}")
                        st.caption(f"예상 시나리오: {report['step7']['mid_scenario']}")

                    st.success(f"**종합 결론:** {report['step7']['conclusion']}")

            status.update(label="분석 완료", state="complete", expanded=False)
