# 📱 핸드폰에서 종목 검색기 쓰는 법 (무료)

이 앱은 **모바일 화면 최적화(반응형 UI)**가 적용되어 있어, 무료 클라우드에 올려두면 **아이폰·갤럭시 홈 화면에 앱 아이콘처럼 추가**해서 언제든 실시간 KRX 시세·수급·7단계 종목 분석을 볼 수 있습니다.

---

## 방법 1. 어디서나 쓰기 (추천 · Streamlit Community Cloud 무료)

1. **GitHub에 업로드**
   - [github.com](https://github.com)에 로그인하고 **New repository**를 만듭니다 (예: `stock-scanner`, Private/Public 선택 가능).
   - 압축을 푼 폴더 안의 모든 파일(`app.py`, `data_fetcher.py`, `ai_analyzer.py`, `requirements.txt`, `.streamlit/config.toml`)을 업로드합니다.

2. **Streamlit Cloud에서 1분 배포**
   - [share.streamlit.io](https://share.streamlit.io) 접속 → GitHub 계정으로 로그인.
   - **Create app** 클릭 → 방금 만든 저장소(`stock-scanner`), Branch `main`, Main file path `app.py` 선택.
   - (선택) **Advanced settings → Secrets**에 아래 형식으로 API 키를 넣으면 매번 입력할 필요가 없습니다.
     ```toml
     OPENDART_API_KEY = "발급받은_DART_키"
     GEMINI_API_KEY = "발급받은_GEMINI_키"
     ```
   - **Deploy!** 버튼을 누르면 약 2~3분 뒤 `https://내앱이름.streamlit.app` 주소가 생성됩니다.

3. **핸드폰 홈 화면에 앱처럼 추가**
   - **아이폰(Safari):** 발급된 주소 접속 → 하단 **공유 버튼(□↑)** → **홈 화면에 추가**
   - **안드로이드(Chrome):** 발급된 주소 접속 → 우측 상단 **⋮ 메뉴** → **홈 화면에 추가 / 앱 설치**

이제 PC를 꺼두어도 핸드폰에서 아이콘만 누르면 바로 열립니다.

---

## 방법 2. 같은 와이파이 안에서만 쓰기 (PC 켠 상태)

1. PC에서 `run_windows.bat` (또는 `./run_mac_linux.sh`) 실행.
2. 터미널에 표시되는 `Network URL: http://192.168.x.x:8501` 주소를 같은 Wi-Fi에 연결된 핸드폰 브라우저에 입력합니다.
