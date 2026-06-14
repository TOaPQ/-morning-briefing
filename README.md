# ☀️ 모닝 브리핑

매일 아침 코인·주식 시장을 **자동으로 조사해 웹페이지로 만들어 주는** 프로그램입니다.
알림(푸시) 없이, **보고 싶을 때 페이지를 열어서** 그날 아침 브리핑을 확인합니다.
폰에서는 홈화면에 추가해 아이콘처럼, PC에서는 즐겨찾기로 — 같은 주소를 둘 다 지원합니다.

만드는 내용
- 코인 시세·24h/7d 등락률·시가총액·BTC 도미넌스 (CoinGecko, 무료)
- 공포·탐욕 지수 (alternative.me, 무료)
- 경제·코인 뉴스 헤드라인 (RSS, 무료)
- (선택) Claude 분석으로 **반등 시그널·주식 테마·관련주**까지 요약
- **월간 달력**: 내 일정을 직접 기록(기기에 저장) + 시장 중요 일정 표시

> ⚠️ 출력은 정보 제공용이며 투자 자문이 아닙니다.

---

## A. 클라우드로 매일 자동 (추천 · 폰/PC 둘 다, 컴퓨터 안 켜도 됨)

GitHub 의 무료 기능만으로 매일 아침 브리핑을 만들어 **웹페이지로 게시**합니다.

1. **GitHub 가입** (github.com, 무료) 후 **새 저장소(repository)** 생성
   - 무료 GitHub Pages 는 공개(public) 저장소가 가장 간단합니다.
     게시되는 건 시장 정보 페이지뿐이고, **API 키 등 비밀값은 페이지에 들어가지 않습니다.**
2. 이 폴더의 파일들을 그 저장소에 올립니다 (zip 풀어서 업로드 또는 git push).
3. 저장소 **Settings → Pages → Build and deployment → Source 를 "GitHub Actions"** 로 설정.
4. (선택, 추천) 똑똑한 요약을 원하면 **Settings → Secrets and variables → Actions → New repository secret**
   에 `ANTHROPIC_API_KEY` 추가 (값은 console.anthropic.com 에서 발급).
   - 키가 없어도 시세 + 뉴스 + 달력(내 일정)은 작동합니다. 키가 있으면 분석 + 달력의 시장 일정까지 채워집니다.
   - 시장 일정 날짜를 정확히 받으려면 Secret 에 `USE_WEB_SEARCH` = `1` 추가(웹검색, 소액 추가비용).
5. **Actions 탭 → "모닝 브리핑" → Run workflow ▶** 로 한 번 수동 실행해 테스트.
6. 완료되면 페이지 주소가 생깁니다: `https://<아이디>.github.io/<저장소이름>/`
   - **폰**: 그 주소를 브라우저로 열고 → 공유 → "홈 화면에 추가" → 아이콘 완성
   - **PC**: 즐겨찾기에 추가
7. 이후 **매일 07:00(KST)** 자동 실행됩니다. 시간 변경은
   `.github/workflows/daily-briefing.yml` 의 `cron: "0 22 * * *"` 수정 (UTC 기준, 22:00 UTC = 07:00 KST).

> Actions cron 은 서버 사정에 따라 몇 분 늦을 수 있습니다. 페이지 상단의 "업데이트 시각"으로 확인하세요.

---

## B. 내 PC 에서 (클라우드 없이 빠르게 테스트하거나, PC 위주로 쓸 때)

파이썬 3.10+ 필요.

```bash
pip install -r requirements.txt
python briefing.py
```

`site/index.html` 가 생성됩니다. 더블클릭해서 브라우저로 열면 브리핑이 보여요.
- 키를 쓰려면 `.env.example` 를 `.env` 로 복사 후 `ANTHROPIC_API_KEY` 입력.
- 매일 자동 실행은 macOS/Linux 는 cron, 윈도우는 작업 스케줄러로 등록할 수 있지만,
  그 시각에 **PC 가 켜져 있어야** 실행됩니다. (그래서 폰까지 보려면 A 방식을 권장)

---

## (선택) 알림으로도 받기
페이지로 보는 게 기본이지만, 원하면 텔레그램/이메일 발송도 켤 수 있습니다.
`.env`(또는 Actions Secrets)에 `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID` 또는 `SMTP_*` 를 채우면 됩니다.
(자세한 설정은 `.env.example` 참고)

## 커스터마이즈
- 추적 코인: `briefing.py` 상단 `COIN_IDS`
- 뉴스 피드: `NEWS_FEEDS` 의 RSS 주소 (막힌 피드는 자동으로 건너뜀)
- 헤드라인 개수: `HEADLINES_PER_FEED`

## 문제 해결
- CoinGecko 403/429 → 무료 호출 제한. 하루 1회면 보통 괜찮습니다.
- 특정 뉴스가 비어 있으면 그 RSS 주소가 바뀐 것 → `NEWS_FEEDS` 교체.
