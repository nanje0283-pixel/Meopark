from __future__ import annotations

import json
from typing import Any, Dict, List


def _fmt_krw_eok(val: int | float | None) -> str:
    if val is None:
        return "DART API 키 입력 시 조회"
    eok = val / 1e8
    if abs(eok) >= 10000:
        return f"{eok / 10000:,.2f}조원 ({eok:,.0f}억원)"
    return f"{eok:,.0f}억원"


def build_rule_based_report(data: Dict[str, Any]) -> Dict[str, Any]:
    """API 키 없이도 실제 KRX·뉴스·DART 수치만으로 7단계 분석 리포트를 생성합니다."""
    fin = data.get("financials") or {}
    f_val = data["foreign_20d_val_eok"]
    i_val = data["inst_20d_val_eok"]
    ret5 = data["ret_5d"]
    vol_m = data["vol_mult"]
    ma_align = data["ma_align"]
    trend60 = data["trend_60d_pct"]
    pct_high = data["pct_of_high"]

    # 단기·스윙 점수 산정 (실제 수급 + 추세 + 거래량 기반)
    short_score = 0
    short_reasons: List[str] = []
    if f_val > 0 and i_val > 0:
        short_score += 2
        short_reasons.append(f"외국인({f_val:+,.1f}억)·기관({i_val:+,.1f}억) 최근 20거래일 동반 순매수")
    elif f_val > 0 or i_val > 0:
        short_score += 1
        buyer = "외국인" if f_val > 0 else "기관"
        val = f_val if f_val > 0 else i_val
        short_reasons.append(f"최근 20거래일 {buyer} 중심 순매수({val:+,.1f}억) 유입")
    else:
        short_score -= 1
        short_reasons.append(f"최근 20거래일 외국인({f_val:+,.1f}억)·기관({i_val:+,.1f}억) 동반 매도 우위")

    if "정배열" in ma_align:
        short_score += 1
        short_reasons.append(f"이동평균선 {ma_align}으로 상승 추세 유지")
    elif "역배열" in ma_align:
        short_score -= 1
        short_reasons.append(f"이동평균선 {ma_align} 구간으로 상단 매물 저항 주의")

    if vol_m >= 1.8 and ret5 > 0:
        short_score += 1
        short_reasons.append(f"거래량 20일 평균 대비 {vol_m:.1f}배 증가 및 5일 수익률 {ret5:+.2f}%")
    elif ret5 > 18:
        short_reasons.append(f"단기 5일 누적 {ret5:+.2f}% 급등으로 추격 매수보다 눌림목 확인 유리")

    if short_score >= 3:
        short_verdict = "분할 매수"
    elif short_score >= 1:
        short_verdict = "분할 매수"
    elif short_score == 0:
        short_verdict = "관망"
    else:
        short_verdict = "패스"

    # 중장기 점수 산정 (밸류에이션 + 재무 + 고점 대비 위치)
    mid_score = 0
    mid_reasons: List[str] = []
    if 0 < data["per"] <= 15:
        mid_score += 1
        mid_reasons.append(f"PER {data['per']}배 수준으로 밸류에이션 부담이 상대적으로 낮음")
    elif data["per"] > 35:
        mid_score -= 1
        mid_reasons.append(f"PER {data['per']}배로 고밸류에이션 구간, 실적 성장 확인 필수")

    if data["div_yield"] >= 2.5:
        mid_score += 1
        mid_reasons.append(f"배당수익률 {data['div_yield']:.2f}%로 하방 경직성 기대")

    if fin.get("debt_ratio") is not None:
        dr = fin["debt_ratio"]
        if dr < 100:
            mid_score += 1
            mid_reasons.append(f"부채비율 {dr:.1f}%로 재무 건전성 양호")
        elif dr > 200:
            mid_score -= 1
            mid_reasons.append(f"부채비율 {dr:.1f}%로 재무 리스크 점검 필요")

    if not mid_reasons:
        mid_reasons.append(f"60일 추세 {trend60:+.1f}% 및 52주 고점 대비 {data['from_high_pct']:.1f}% 위치 감안")

    if mid_score >= 2:
        mid_verdict = "분할 매수"
    elif mid_score >= 0:
        mid_verdict = "관망"
    else:
        mid_verdict = "패스"

    news_titles = [n["title"] for n in data.get("news", [])[:5]]
    disc_titles = [f"[{d['date']}] {d['title']}" for d in data.get("disclosures", [])[:5]]

    return {
        "engine": "실데이터 규칙 기반 분석 (KRX)",
        "step1": {
            "bullets": [
                f"시가총액: {data['mcap_eok']:,.0f}억원 ({data['market']} · {data['sector']})",
                f"밸류에이션: PER {data['per']}배 / PBR {data['pbr']}배 / 배당수익률 {data['div_yield']:.2f}%",
                f"재무 기간: {fin.get('period', 'DART API 키 미입력')}",
                f"매출액: {_fmt_krw_eok(fin.get('매출액'))} / 영업이익: {_fmt_krw_eok(fin.get('영업이익'))}",
                f"당기순이익: {_fmt_krw_eok(fin.get('당기순이익'))}",
                f"부채비율: {fin['debt_ratio']:.1f}% / 영업이익률: {fin['op_margin']:.1f}%"
                if fin.get("debt_ratio") is not None and fin.get("op_margin") is not None
                else "부채비율 / 영업이익률: DART API 키 입력 시 자동 계산",
            ],
            "summary": f"기준일({data['trade_date']}) KRX 공식 시세 기준 시총 {data['mcap_eok']:,.0f}억원의 {data['sector']} 종목입니다.",
        },
        "step2": {
            "bullets": (
                [f"DART 공시 {len(disc_titles)}건 조회됨: " + " / ".join(disc_titles[:3])]
                if disc_titles
                else ["최근 3개월 DART 공시: OpenDART API 키를 입력하면 실시간 공시가 표시됩니다."]
            )
            + (
                [f"최근 뉴스 {len(news_titles)}건: {t}" for t in news_titles[:3]]
                if news_titles
                else ["최근 뉴스 헤드라인을 불러오지 못했습니다."]
            ),
            "summary": "최신 공시와 뉴스 헤드라인의 재료 지속성 및 실적 연결 여부를 확인하세요.",
        },
        "step3": {
            "bullets": [
                f"KRX 업종/테마: {data['sector']}",
                f"최근 5거래일 누적 등락률: {ret5:+.2f}%",
                f"최근 거래량 배수(20일 평균 대비): {vol_m:.2f}배",
            ],
            "summary": f"{data['sector']} 내에서 거래량 배수({vol_m:.2f}배)와 5일 탄력을 함께 체크할 구간입니다.",
        },
        "step4": {
            "bullets": [
                f"최근 20거래일 외국인 순매수 대금: {f_val:+,.1f}억원",
                f"최근 20거래일 기관 순매수 대금: {i_val:+,.1f}억원",
                f"최근 20거래일 개인 순매수 대금: {data['indiv_20d_val_eok']:+,.1f}억원",
                f"외국인 지분율: {data['foreign_ratio']:.2f}%"
                if data.get("foreign_ratio") is not None
                else "외국인 지분율: 조회 불가",
            ],
            "summary": (
                "외국인·기관 동반 순매수로 수급이 우호적입니다."
                if f_val > 0 and i_val > 0
                else ("외국인·기관 매도 우위로 수급 전환 확인이 필요합니다." if f_val < 0 and i_val < 0 else "수급 주체 간 매수·매도가 엇갈리는 구간입니다.")
            ),
        },
        "step5": {
            "bullets": [
                f"현재가: {data['last_close']:,}원 (기준일 {data['trade_date']})",
                f"52주 최고가·최저가: {data['high_52w']:,}원 / {data['low_52w']:,}원",
                f"현재가의 52주 고점 대비 위치: {pct_high:.1f}% ({data['from_high_pct']:.1f}%)",
                f"이동평균선: {ma_align} (5일 {data['ma5']:,.0f} / 20일 {data['ma20']:,.0f} / 60일 {data['ma60']:,.0f})",
                f"60일 추세: {trend60:+.1f}% · 최근 16일 박스권: {data['box_low']:,}원 ~ {data['box_high']:,}원",
            ],
            "summary": f"52주 고점 대비 {data['from_high_pct']:.1f}% 위치에서 {ma_align} 흐름을 보이고 있습니다.",
        },
        "step6": {
            "short_risk": f"단기 거래량 급변({vol_m:.1f}배) 및 최근 16일 박스권 상·하단 이탈 변동성",
            "mid_risk": "업황 사이클 변동 및 실적·공시 지표의 컨센서스 하회 가능성",
        },
        "step7": {
            "short_verdict": short_verdict,
            "short_reasons": short_reasons[:3],
            "short_scenario": f"향후 1~4주 최근 박스권({data['box_low']:,}원 ~ {data['box_high']:,}원) 돌파·지지 여부와 20일선({data['ma20']:,.0f}원) 안착 여부가 핵심.",
            "mid_verdict": mid_verdict,
            "mid_reasons": mid_reasons[:3],
            "mid_scenario": "향후 3~12개월 분기 실적 추이 및 외국인·기관 수급 방향성 확인 후 비중 조절.",
            "conclusion": (
                f"{data['name']}({data['code']})은(는) 실제 KRX 기준 현재가 {data['last_close']:,}원(52주 고점 대비 {data['from_high_pct']:.1f}%)에 위치하며, "
                f"단기 수급 판단은 '{short_verdict}', 중장기 관점은 '{mid_verdict}'입니다. "
                "더 정교한 문장형 리포트를 원하시면 사이드바에 Gemini / OpenAI / Claude API 키를 입력해 보세요."
            ),
        },
    }


def _build_llm_prompt(data: Dict[str, Any]) -> str:
    payload = {
        "name": data["name"],
        "code": data["code"],
        "market": data["market"],
        "sector": data["sector"],
        "trade_date": data["trade_date"],
        "last_close": data["last_close"],
        "mcap_eok": data["mcap_eok"],
        "per": data["per"],
        "pbr": data["pbr"],
        "div_yield": data["div_yield"],
        "high_52w": data["high_52w"],
        "low_52w": data["low_52w"],
        "from_high_pct": data["from_high_pct"],
        "ret_5d": data["ret_5d"],
        "vol_mult": data["vol_mult"],
        "ma_align": data["ma_align"],
        "trend_60d_pct": data["trend_60d_pct"],
        "box_low": data["box_low"],
        "box_high": data["box_high"],
        "foreign_20d_val_eok": data["foreign_20d_val_eok"],
        "inst_20d_val_eok": data["inst_20d_val_eok"],
        "indiv_20d_val_eok": data["indiv_20d_val_eok"],
        "foreign_ratio": data["foreign_ratio"],
        "financials": data.get("financials", {}),
        "disclosures": data.get("disclosures", [])[:8],
        "news": [n["title"] for n in data.get("news", [])[:8]],
    }
    return f"""당신은 한국 주식 전문 애널리스트입니다. 아래 제공된 실제 KRX/DART/뉴스 JSON 데이터만을 근거로 7단계 종목 분석 리포트를 JSON으로 작성하세요.
없는 수치는 절대 지어내지 말고, 확인 불가한 항목은 '데이터 미제공'으로 표기하세요.
판단 결과(short_verdict, mid_verdict)는 반드시 '즉시 진입', '분할 매수', '관망', '패스' 중 하나여야 합니다.

입력 데이터:
{json.dumps(payload, ensure_ascii=False)}

출력 JSON 스키마 (코드블록 없이 순수 JSON만 반환):
{{
  "step1": {{"bullets": ["..."], "summary": "한 줄 해석"}},
  "step2": {{"bullets": ["..."], "summary": "한 줄 해석"}},
  "step3": {{"bullets": ["..."], "summary": "한 줄 해석"}},
  "step4": {{"bullets": ["..."], "summary": "한 줄 해석"}},
  "step5": {{"bullets": ["..."], "summary": "한 줄 해석"}},
  "step6": {{"short_risk": "...", "mid_risk": "..."}},
  "step7": {{
    "short_verdict": "분할 매수",
    "short_reasons": ["근거1", "근거2", "근거3"],
    "short_scenario": "...",
    "mid_verdict": "관망",
    "mid_reasons": ["근거1", "근거2"],
    "mid_scenario": "...",
    "conclusion": "종합 결론"
  }}
}}"""


def _extract_json(text: str) -> Dict[str, Any]:
    s = text.strip()
    if s.startswith("```"):
        s = s.split("```", 2)[1]
        if s.startswith("json"):
            s = s[4:]
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1:
        s = s[start : end + 1]
    return json.loads(s)


def generate_analysis_report(
    data: Dict[str, Any],
    provider: str = "자동(규칙 기반)",
    api_key: str = "",
) -> Dict[str, Any]:
    """선택된 LLM 엔진 또는 규칙 기반으로 7단계 분석 리포트를 생성합니다."""
    if not api_key or provider == "자동(규칙 기반)":
        return build_rule_based_report(data)

    prompt = _build_llm_prompt(data)
    try:
        if provider == "Gemini":
            from google import genai
            client = genai.Client(api_key=api_key.strip())
            res = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            parsed = _extract_json(res.text)
            parsed["engine"] = "Gemini 2.5 Flash (실데이터)"
            return parsed

        if provider == "OpenAI":
            from openai import OpenAI
            client = OpenAI(api_key=api_key.strip())
            res = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
            )
            parsed = _extract_json(res.choices[0].message.content or "")
            parsed["engine"] = "OpenAI GPT-4o-mini (실데이터)"
            return parsed

        if provider == "Claude":
            import anthropic
            client = anthropic.Anthropic(api_key=api_key.strip())
            res = client.messages.create(
                model="claude-3-5-sonnet-latest",
                max_tokens=1800,
                messages=[{"role": "user", "content": prompt}],
            )
            parsed = _extract_json(res.content[0].text)
            parsed["engine"] = "Claude (실데이터)"
            return parsed
    except Exception as e:
        fallback = build_rule_based_report(data)
        fallback["engine"] = f"규칙 기반 (AI 호출 오류: {type(e).__name__})"
        return fallback

    return build_rule_based_report(data)
