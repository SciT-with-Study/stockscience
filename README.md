# StockScience

HB Radar 구조를 참고한 한국 증시 종합 대시보드. 단일 `index.html` + 실데이터 수집 스크립트 `fetch_data.py`.

- **컨디션 점수(0~100)** · 다음날 상승/하락 확률 · 리스크 지수
- **6팩터**: 수급 · 매크로 · 기술적 · 투심 · 이벤트 · 통계 (레이더 차트)
- **🌙 야간선물 탭**: 해외 지수선물(ES=F/NQ=F)·SOX·USD/KRW 기반 야간 동향 + 종합 신호
- **🗺️ 마켓맵**: 시총 상위 45종목 트리맵 (크기=시가총액, 색=등락률, Finviz 스타일)
- **AI 분석**: Google Gemini API로 시장요약 · 투자전략 · 기술해설 · 3-AI 토론

## 구조

```
stockscience/
├─ index.html        대시보드 (data.json을 불러와 표시, 없으면 더미로 폴백)
├─ fetch_data.py     실데이터 수집 → data.json 생성
├─ data.json         생성물 (커밋해서 배포하거나 매일 갱신)
├─ og.jpg            링크 공유 이미지
├─ requirements.txt
└─ .github/workflows/update-stock-data.yml   자동 갱신
```

## 실데이터 갱신

```bash
pip install -r requirements.txt
python fetch_data.py        # → data.json 생성/갱신
```

데이터 소스 (모두 무료, API 키 불필요):

| 항목 | 소스 |
|---|---|
| 코스피/코스닥 지수 OHLCV | FinanceDataReader `KS11` / `KQ11` |
| 야간선물·해외·환율 | yfinance `ES=F` `NQ=F` `^SOX` `^VIX` `^TNX` `KRW=X` |
| 기술적(MA·RSI)·매크로·투심·통계 | 위 데이터로 계산 (`fetch_data.py` 내 순수 함수) |
| 마켓맵(시총·등락 종목) | FinanceDataReader `StockListing('KOSPI'/'KOSDAQ')` |

### 수급(외국인/기관/개인) 실데이터 — 선택
KRX가 투자자별 데이터를 로그인 뒤로 옮겨, `pykrx`는 KRX 계정이 필요합니다. 환경변수를 설정하면 자동으로 실수급을 채웁니다:

```bash
# Windows PowerShell
$env:KRX_ID="아이디"; $env:KRX_PW="비밀번호"; python fetch_data.py
```
설정하지 않으면 수급 팩터는 **중립(50) 추정**으로 표시되고, 상단 수급은 "KRX 연동 필요"로 나옵니다.

## 자동화 (매일 자동 갱신) — GitHub Actions

`.github/workflows/update-stock-data.yml` 이 들어 있습니다. GitHub 에 올리면 동작합니다.

- **평일 하루 2회 자동 실행** — 15:45 KST(한국 장 마감 후), 06:45 KST(미국 장 마감 후). Actions 탭에서 수동 실행도 가능.
- `fetch_data.py` 실행 → `data.json` 이 바뀌면 자동 커밋(`git pull --rebase` 후 푸시) → 정적 호스팅(GitHub Pages/Cloudflare Pages 등)이 새 파일을 보여 줍니다.
- 클라우드에서 `pykrx` 는 KRX 로그인이 없어 생략 → 수급은 중립 추정(원하면 Actions Secrets 에 `KRX_ID`/`KRX_PW` 를 넣고 워크플로에 env 로 주입).
- 대시보드는 열린 상태에서도 15분마다 / 탭 복귀 시 `data.json` 을 다시 불러옵니다.

**배포 주소는 아직 정해지지 않았습니다.** GitHub 에 올린 뒤 할 일:
1. 원격 저장소 연결 후 푸시: `git remote add origin <주소>` → `git push -u origin main`
2. Settings → Actions → General → Workflow permissions → "Read and write permissions"
3. Settings → Pages 에서 켜기(또는 Cloudflare Pages 등에 연결), Actions 탭에서 "Update stock data" 수동 1회 실행

> 봇이 main 에 자동 커밋하므로, 로컬에서 작업 전 `git pull` 로 최신 `data.json` 을 먼저 받으세요.

### (대안) Windows 작업 스케줄러
내 PC에서 돌리려면: 매일 `python fetch_data.py` → `git commit -am ...` → `git push` 를 배치(.bat)로 만들어 작업 스케줄러에 등록. 단, 그 시각에 PC가 켜져 있어야 합니다.

## 야간선물에 대한 정직한 한계

코스피200 야간선물의 **실시간 무료 피드는 존재하지 않습니다**(거래소/증권사 HTS 전용). 따라서 야간선물 탭은 실제 트레이더가 보는 **해외 지수선물 + 반도체(SOX) + 환율** 기반의 **추정 신호**입니다. SOX는 삼성전자·SK하이닉스 비중이 큰 코스피의 다음날 개장을 가장 잘 예측합니다. 실제 코스피200 야간선물 값은 탭의 **수동 입력**칸에 직접 넣을 수 있습니다.

## 배포 시 주의 (Gemini 키)

AI 기능은 브라우저에서 Gemini를 직접 호출하며 키를 localStorage에 저장합니다. **개인용에만 적합** — 공개 배포 시 키가 노출되니 별도 백엔드 프록시를 두세요.

## 면책

표시 정보는 투자 판단의 참고 자료이며, 매수·매도를 권유하지 않습니다. 확률·점수는 설명 가능한 휴리스틱이지 검증된 예측이 아닙니다. 투자 책임은 본인에게 있습니다.

ⓒ StockScience
