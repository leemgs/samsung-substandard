# samsung-substandard docs

> 이 폴더는 **등외급몰 알리미의 GitHub Pages 웹앱**입니다. GitHub Actions가 화·목에 수집한 결과(`data/*.json`)를 보여 주고, 알림받을 하위 카테고리를 체크·저장하는 화면을 제공합니다.

## 한눈에 보기

| 항목 | 값 | 근거 |
|---|---|---|
| HTML 페이지 | **7개** (리다이렉트 `keywords.html` 포함) | `docs/*.html` |
| JS 모듈 | `js/` 5개 (공통 `common.js` + 페이지별 4개), `assets/` 2개 (`site.js`, `result-viz.js`) | `docs/js/`, `docs/assets/` |
| 데이터 파일 | 4개 — `latest.json`, `keywords.json`, `categories.json`, `market_prices.json` | `docs/data/` |
| 카테고리 목록 | 5개 분류 · 하위 카테고리 25개 (산출: `groups[].subs` 개수 합) | `data/categories.json` |
| 마지막 확인 | 2026-12-31 19:41 KST | `data/latest.json` `checked_at` |
| 자동 확인 | 화·목 12:10~18:10 KST, 1시간 간격 (`cron "10 3-9 * * 2,4"`) | `.github/workflows/familynet-alert.yml` |
| 접근 | 접속 코드 게이트 — 코드가 아니라 **SHA-256 해시만** 저장 | `config/access.json`, `assets/site.js` |

```mermaid
xychart-beta
    title "분류별 하위 카테고리 수 (data/categories.json)"
    x-axis [ "TV", "주방가전", "리빙가전", "PC/주변기기", "오디오" ]
    y-axis "하위 카테고리" 0 --> 14
    bar [2, 6, 12, 4, 1]
```

## 페이지 맵

| 페이지 파일 | 무엇을 보여 주나 (`<title>` / `<h1>`) | JS | 읽는 데이터 |
|---|---|---|---|
| `index.html` | 🏠 홈 — 대시보드, 마지막 확인·다음 실행 | `js/home.js` | `latest.json`, `keywords.json` |
| `categories.html` | 🗂️ 카테고리 — 하위 카테고리 체크·저장, 수신 이메일 | `js/categories.js` | `categories.json`, `keywords.json` → GitHub API로 저장 |
| `results.html` | 📋 확인 결과 — 검색·필터·정렬, 직원가 vs 판매가 | `js/results.js`, `assets/result-viz.js` | `latest.json`, `keywords.json`, `categories.json`, `market_prices.json` |
| `settings.html` | ⚙️ 설정 — 저장소·토큰 등록(이 브라우저에만 보관) | `js/settings.js` | — |
| `schedule.html` | 🗓️ 운영 안내 — 자동 확인 구조, 정기 등록 시간, 스케줄, 문제 해결 | — | — |
| `guide.html` | 📖 이용 가이드 — 등외품이란, 구매대상, 수량 제한, 파킹시간, FAQ | — | — |
| `keywords.html` | 카테고리로 이동 (예전 주소 리다이렉트) | — | — |

모든 페이지는 `assets/site.js`(접속 코드 게이트)를 먼저 불러오고, 페이지 모듈은 `js/common.js`(메뉴·테마·데이터 로더·GitHub API 저장)를 가져다 씁니다.

## 데이터 흐름

```mermaid
flowchart LR
    subgraph CI["🤖 familynet-alert.yml"]
        CRON["화·목 12:10~18:10 KST<br/>또는 수동 실행"]
        CHK["scripts/check_items.py<br/>Playwright 로그인 → 수집 → 매칭"]
        MP["scripts/market_prices.py<br/>네이버 · 쿠팡 공식 API"]
        ISS["scripts/post_issue.py<br/>GitHub 이슈 기록"]
        CRON --> CHK --> MP
        CHK --> ISS
    end
    SITE[("등외급몰 사이트")]
    CHK <-->|"로그인 · 목록"| SITE
    CHK -->|"메일"| MAIL["📧 Gmail SMTP"]
    subgraph DATA["📁 docs/data + state"]
        LT[("latest.json")]
        CT[("categories.json")]
        MK[("market_prices.json")]
        KW[("keywords.json<br/>watch_categories")]
        SEEN[("state/seen.json")]
    end
    CHK -->|"자동 커밋"| LT
    CHK -->|"자동 커밋"| CT
    CHK -->|"자동 커밋"| SEEN
    MP -->|"자동 커밋"| MK
    KW -->|"체크한 카테고리"| CHK
    subgraph WEB["🌐 웹앱"]
        HOME["index.html"]
        CAT["categories.html"]
        RES["results.html"]
        SET["settings.html<br/>저장소 · 토큰"]
    end
    LT --> HOME
    LT --> RES
    MK --> RES
    CT --> CAT
    CAT -->|"GitHub API 커밋"| KW
    SET -.->|"토큰 제공"| CAT
```

> [!NOTE]
> 워크플로의 상태 커밋은 `state/seen.json`, `docs/data/latest.json`, `docs/data/market_prices.json`, `docs/data/categories.json`을 함께 올립니다(`familynet-alert.yml`). `keywords.json`은 웹앱 **카테고리** 페이지가 저장합니다.

## 기능 카드

| | 기능 | 하는 일 | 근거 |
|---|---|---|---|
| 📧 | 화·목 메일 알림 | 체크한 하위 카테고리의 🆕 신규 + 판매 중 물품, 하루 한 번 | 루트 README "메일 발송 규칙" |
| 🗂️ | 카테고리 관리 | 하위 카테고리 체크 → `watch_categories` 저장, 새로 체크한 카테고리는 기준선부터 | 루트 README "카테고리 메뉴로 알림받기" |
| 📋 | 확인 결과 | 검색·필터·정렬, 할인율 높은순, 결과 시각화 | `results.html`, `assets/result-viz.js` |
| 💸 | 직원가 vs 판매가 | 네이버 쇼핑/쿠팡 신제품 최저가와 할인율(참고값, 키 등록 시) | 루트 README "판매가 표시" |
| 📝 | 이슈 기록 | 메일을 보낸 날 같은 내용을 이슈(라벨 `alert`)로 기록 | `scripts/post_issue.py` |
| 🗓️ | 운영 안내·가이드 | 자동 확인 스케줄, 파킹시간, 구매 규칙 FAQ | `schedule.html`, `guide.html` |

> [!WARNING]
> 접속 코드 게이트는 정적 사이트의 간단한 접근 제한입니다. `data/*.json`과 `config/*.json`은 URL로 직접 받을 수 있고, 저장소가 public이면 이슈 내용도 공개됩니다(루트 README "접근 제한", "GitHub 이슈 기록").

> [!IMPORTANT]
> 화·목 00:00~12:00(상품 등재 시간)에는 사이트가 로그인을 막으므로 실행하면 실패합니다. GitHub `schedule`은 지연·누락될 수 있어 루트 README는 외부 스케줄러 사용을 권장합니다.

## 어떻게 갱신하나

1. **알림 카테고리**: 웹앱 **설정**에 저장소·토큰(Contents: Read and write)을 등록 → **카테고리**에서 체크 후 저장. 토큰 없이는 `data/keywords.json`의 `watch_categories`를 직접 고칩니다.
2. **카테고리 URL 갱신**: Actions → *Familynet Alert* → **Run workflow**에서 `discover`를 켜고 실행하면 `data/categories.json`이 채워집니다.
3. **결과 데이터**: 예약 실행(또는 수동 실행)이 `latest.json`·`market_prices.json`·`categories.json`과 `state/seen.json`을 자동 커밋합니다. 점검만 하려면 `dry_run`.
4. **판매가 수동 입력**: `data/market_prices.json`의 `models`에 모델명 키로 적으면 자동 조회가 덮어쓰지 않습니다.
5. **접속 코드 변경**: 새 코드의 SHA-256 해시(`python scripts/access_digest.py`)를 `config/access.json`의 `codes`에 넣고 push합니다.
6. 변경 후 확인: `node --test tests/results-page.test.cjs`, `for f in docs/js/*.js docs/assets/site.js; do node --check "$f"; done`.

## 어디서부터 읽을까

1. **알림만 받고 싶다** → `settings.html` → `categories.html` → 화·목 메일 확인.
2. **지금 파는 물품을 보고 싶다** → `results.html`(할인율 높은순 정렬).
3. **실행이 안 돈다** → `schedule.html` "문제 해결" → Actions 로그의 `debug` 아티팩트.
4. **구매 규칙이 궁금하다** → `guide.html`.

## 폴더 구조

```text
docs/                       ← GitHub Pages 웹앱 (main /docs)
├── README.md               ← 이 허브 문서
├── index.html · categories.html · results.html · settings.html
├── schedule.html · guide.html · keywords.html (리다이렉트)
├── style.css
├── js/
│   ├── common.js           ← 메뉴 · 테마 · 데이터 로더 · GitHub API 저장
│   └── home.js · categories.js · results.js · settings.js
├── assets/
│   ├── site.js             ← 접속 코드 게이트
│   └── result-viz.js       ← 확인 결과 시각화
├── config/access.json      ← 접속 코드 SHA-256 해시
└── data/
    ├── latest.json         ← 마지막 확인 결과 (Actions 커밋)
    ├── categories.json     ← 분류 · 하위 카테고리 (Actions 커밋)
    ├── market_prices.json  ← 판매가 캐시 (Actions 커밋 · 수동 입력 가능)
    └── keywords.json       ← 체크한 카테고리 (웹앱 저장)
```
