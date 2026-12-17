#!/usr/bin/env bash
set -e
echo "============================================"
echo "  종목 검색기 (THEME SCANNER · ANALYST)"
echo "============================================"

if [ ! -d ".venv" ]; then
  echo "[1/3] 가상환경(.venv)을 생성합니다..."
  python3 -m venv .venv
fi

source .venv/bin/activate
echo "[2/3] 필수 패키지를 설치/확인합니다..."
pip install --upgrade pip -q
pip install -r requirements.txt -q

echo "[3/3] 종목 검색기 웹 화면을 실행합니다..."
streamlit run app.py
