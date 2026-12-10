# 황금키형 매매 도우미 설계서

기준 문서: CLAUDE.md, docs/spec.md. 키움 API의 api-id·입력값·단위는 kiwoom-spec MCP(spec_show)로 확인했다. 숫자 기준값은 모두 config.yaml 기본값이다.

## 0. 설계 원칙

- **프로세스 2종**: ① 화면 프로세스 `python -m goldkey run`은 PySide6 창이다. 키움 조회·실시간은 **별도 작업 스레드**(`app/worker.py`의 QThread, 자체 asyncio 루프, 계산은 Qt 없는 `app/service.py`)가 하고, 결과를 바꿀 수 없는 스냅샷(`app/state.py`)으로 Qt 시그널에 실어 보낸다. 화면 스레드는 그리기만 하고 키움을 부르지 않는다(처음 계획한 qasync 한 루프 방식 대신, 2026-12-06 6단계). ② 일괄 작업 프로세스 `python -m goldkey job <premarket|close|nightly|backfill|finance>`는 화면 없이 돌고, Windows 작업 스케줄러가 부른다(등록은 platform_utils).
- **키움 호출은 한 곳에서만**: `kiwoom/client.py`가 0.25초 간격, 429·1700~1702 재시도(2초 쉬고 최대 3번), 연속조회(cont-yn/next-key)를 맡는다. 두 프로세스가 동시에 키움을 부르지 않도록 `data/kiwoom.lock` 파일 잠금을 쓴다.
- **주문 차단**: client는 허용 목록(아래 4장 표의 api-id)에 있는 것만 보내고 `kt`로 시작하는 api-id는 예외를 낸다. 테스트로 이를 확인한다.
- **단위 통일**: DB에는 금액은 원(정수), 가격은 원(정수), 등락률은 %(실수)로 넣는다. 변환은 `kiwoom/parse.py` 한 곳에서 한다(예: ka10081 거래대금 백만원, ka10083 월봉 거래대금 원, ka10051 순매수 억원).
- **종가 = 정규장 종가(2026-12-07)**: 판정(종가 돌파·골든크로스·끼·전일 종가)에 쓰는 `daily_bars.close`는 정규장 종가다. 2026-09-14 애프터마켓 시작 뒤 ka10081 종가는 20시 마지막 체결가라서, 원래 값은 `close_ext`에 남기고 `close`는 다음 날 기준가로 고친다(7장 12번). **한계**: 9/14 이후 고가·저가·시가·거래량·거래대금은 정규장 값을 알 수 없어 애프터마켓이 섞인 그대로다. 그래서 M2(고가 최고값)와 '거래량 2배'는 정규장 기준보다 조금 클 수 있다. **나중 후보**: 15:35(애프터마켓 전)에 ka10095로 정규장 시·고·저·종·거래량을 저장(앱 또는 작업 스케줄러).
- **비밀값**: .env에서만 읽는다. 토큰은 메모리에만 둔다. **가림(2026-12-08 구현, `goldkey/logging_setup.py`)**: `redact()`가 `crtfc_key=…`·`appkey`·`secretkey`·`token`(쿼리·JSON 형태)·`Bearer …`, 그리고 .env에서 읽은 키 값 자체(`register_secret`, 키움 appkey·secretkey·발급받은 토큰·DART 키)를 `***`로 바꾼다. 모든 로그 핸들러는 `RedactingFormatter`(메시지 + 트레이스백 전체), 명령 진입점의 `실패: …` 출력·`sys.excepthook`·`KiwoomError`·`DartError` 메시지·job_runs 메시지도 redact를 거친다. DART 키는 URL 쿼리에 들어가므로 httpx 예외는 종류 이름만 남긴다. tests/test_redact.py로 확인.
- **거래소 구분 한 값**: config의 `exchange`(KRX 또는 통합) 하나로 모든 시세 호출을 맞춘다. `kiwoom/rest.py`와 `realtime.py`가 이 값을 각 API 형식으로 바꿔 넣는다. **KRX로 정했다(2026-12-06).**

  | API | exchange=KRX | exchange=통합 |
  | --- | --- | --- |
  | ka10032, ka90001, ka90002, ka10051 | stex_tp=1 | stex_tp=3 |
  | ka10095, ka10081, ka10083 (종목코드에 표시) | 005930 | 005930_AL |
  | 0B 실시간 item | 005930 | 005930_AL |
  | ka90005 mrkt_tp / stex_tp | P00101·P10102 / 1 | P001_AL01·P101_AL02 / 3 |
  | ka10173 조건검색 | stex_tp=K (KRX만 지원, 고정) | 같음 |

- **같은 앱키를 쓰는 다른 프로그램**(백필·`job themes`·check 스크립트·Claude Code 키움 MCP)
  - 명세(au10001, 0B·0J)와 키움 공식 SDK에는 새 토큰 발급 때 옛 토큰이 무효가 되는지, WebSocket 중복 LOGIN 때 앞 연결이 끊기는지 **적혀 있지 않다**. SDK는 인증 오류 코드 8005·8031·8103(return_code, 또는 return_msg 안 `[8005:` / `CODE=8005`)이 오면 토큰을 새로 받아 다시 시도한다.
  - **실측(2026-12-06, scripts/check_token_session.py)**: ① 유효기간 안에 토큰을 다시 받으면 **같은 토큰이 온다**(A == B). 옛 토큰으로 조회해도 정상. ② 같은 앱키로 WebSocket에 두 번째 LOGIN하면 **앞 연결이 곧바로 끊긴다**(ConnectionClosedOK "Bye"). 같은 토큰이든 새 토큰이든 같다. → 앱이 켜진 동안 다른 프로그램이 실시간에 접속하면 앱 실시간이 끊기고, 앱이 다시 접속하면 그쪽이 끊긴다. REST는 서로 영향이 없다.
  - **앱이 실시간 연결의 주인이다(2026-12-06 결정)**: 앱은 시작할 때 `data/app.lock`에 OS 파일 잠금을 잡는다(`app/applock.py`, 잠금 자체는 platform_utils; 앱이 죽으면 OS가 풀어 줌). 앱은 하나만 뜬다. WebSocket을 여는 스크립트는 `scripts/_common.require_no_app()`으로, `RealtimeClient(owner=False)`는 run() 시작 때 잠금을 보고 앱이 켜져 있으면 실행을 거부한다(앱만 owner=True). REST만 쓰는 스크립트·백필은 그대로 써도 된다. 키움 MCP 실시간 기능은 앱이 켜진 장중에 쓰지 않는다(CLAUDE.md).
  - **앱은 결과와 상관없이 스스로 복구한다**: REST(`kiwoom/client.py`)는 인증 오류·HTTP 401이면 토큰을 강제로 새로 받아(lock으로 1번만) 한 번 다시 보내고, 그래도 실패하면 KiwoomAuthError. WebSocket(`kiwoom/realtime.py`)은 LOGIN 인증 오류면 토큰을 새로 받고, 끊기거나 `ws_ping_timeout_sec` 동안 아무것도 안 오면 2·4·8…최대 30초 간격으로 다시 접속해 구독(0J+0B)을 복원한다. 60초 안에 5번 넘게 끊기면 30초 쉬고 상태줄에 '다른 프로그램이 같은 키를 쓰는지 확인'을 표시한다. 실시간이 끊긴 동안에도 30초 REST 순위로 화면을 채운다.

  주의(통합을 쓰지 않는 이유): 넥스트레이드(NXT)가 2025년 3월에 시작해서 통합 일봉은 그 전후로 기준이 바뀐다. 또 통합 값에는 08:00 프리마켓 시가와 NXT 거래량이 섞인다. 2026-12-04 실제 비교(scripts/check_aftermarket.py): SK하이닉스 시가 KRX 1,387,000 / 통합 1,395,000, 삼성전자 고가 210,500 / 212,000, 거래량 2,621만 / 4,142만 주(종가는 같음). 통합을 쓰면 3년치 M2·20일 평균 거래량이 2025년 3월 전후로 기준이 달라지고, 갭 관찰(시가 대비)과 거래량 2배 조건도 정규장 기준과 어긋난다.

## 1. 폴더 구조와 파일별 역할

```
Trading/
├─ pyproject.toml, uv.lock, .python-version(3.13)
├─ config.yaml                  모든 기준값(4장 기준, 호출 간격, 한도, 색)
├─ .env.example                 KIWOOM_APPKEY, KIWOOM_SECRETKEY, KIWOOM_MODE=real, DART_API_KEY, NAVER_CLIENT_ID/SECRET (값 없이 이름만)
├─ goldkey/
│  ├─ __main__.py               명령 진입점: run / job <이름> / init-db
│  ├─ config.py                 config.yaml 읽어서 dataclass로, .env 읽기
│  ├─ logging_setup.py          비밀값 가림(redact, RedactingFormatter, register_secret), setup_logging
│  ├─ platform_utils.py         OS 전용 코드 전부: 알림, 소리, 항상 위, 작업 스케줄러 등록
│  ├─ clock.py                  KST 현재 시각(장 운영일 판정은 다음 단계)
│  ├─ db/
│  │  ├─ schema.sql             2장 테이블 정의
│  │  └─ store.py               연결(WAL 모드), 스키마 생성, 테이블별 저장·조회 함수
│  ├─ kiwoom/
│  │  ├─ client.py              REST 공통(토큰, 간격, 재시도, 연속조회, 허용 목록, kt 차단)
│  │  ├─ auth.py                au10001 토큰 발급·만료 전 갱신
│  │  ├─ parse.py               "+12,345", "--30000", "-0" 같은 부호 문자열과 단위 변환
│  │  ├─ rest.py                API별 얇은 함수(ka10032 → list[RankRow] 등), 응답을 dataclass로
│  │  └─ realtime.py            WebSocket 연결·재연결, 0B/0J 등록·해지, 조건검색(ka10171/10173), 100개 한도 관리
│  ├─ dart/
│  │  ├─ client.py              DART 공통(간격·재시도·status 처리·하루 호출 수 api_usage·멈춤선), 예외 메시지 가림
│  │  ├─ api.py                 다중회사 주요계정(fnlttMultiAcnt), 감사의견(accnutAdtorNmNdAdtOpinion) → 행 dataclass
│  │  ├─ corpcode.py            고유번호(corpCode.xml ZIP, data/dart/, 7일마다)
│  │  └─ disclosure.py          (5단계) list.json 수집(새 건수 = total_count − 이미 본 건수만큼 쪽 넘김), 상세 숫자
│  │                            (piicDecsn·cvbdIsDecsn·bdwtIsDecsn·tsstkAqDecsn, 공급계약은 document.xml 원문 표), 정기공시 → 재무 다시 받기 대기
│  ├─ news/
│  │  └─ naver.py               (5단계) 뉴스 검색(apihub 기본·developers), 제목에 종목명 있는 기사만 제목·링크·시각 저장, 23,000에서 멈춤
│  ├─ logic/                    순수 계산(입출력 없음, 테스트 중심)
│  │  ├─ bars.py                계산용 봉 형식(Bar)
│  │  ├─ universe.py            종목 종류 판정(보통주 / 우선주·스팩·ETF·ETN·리츠 등)
│  │  ├─ finance.py             재무 탈락 판정과 사유(호출 없는 순수 함수, 2.3)
│  │  ├─ highs.py               M2, 근접·돌파, 고가 계단으로 N년·역사적 신고가
│  │  ├─ golden_cross.py        5/20 이평, 최근 3일 교차, 장중 교차 임계가
│  │  ├─ volume.py              20일 평균 2배 또는 거래대금 100억
│  │  ├─ three_beat.py          점수(0~4), 리스트 모드(점수순 / 4점만), 태그
│  │  ├─ themes.py              주도 판정(theme_wide: 테마 전체 구성 지표 / top30: +4% 묶기), 대장주, 겹침 묶기, 다중 테마 배정(내 테마 → 연결 → 키움 → 업종), 분류 필요
│  │  ├─ regular_close.py       정규장 종가 규칙 fix_series(다음 날 현재가 − pred_pre, 저가~고가 안일 때만)
│  │  ├─ my_theme_csv.py / theme_links_csv.py  내 테마 사전·키움 테마 연결표·분류 필요 CSV
│  │  ├─ material.py            (5단계) 공시 분류 규칙(config material.rules), 재료 판정(전 거래일 15:30 이후), 중요 공시 판정, 과거 반응
│  │  ├─ comment.py             (5단계) 자동 코멘트 2~4줄(핵심 숫자·영향 범위·종목 상태·과거 반응, 틀은 config)
│  │  ├─ badges.py              끼, 갭 관찰
│  │  ├─ session.py             장 운영일(휴장일 목록), 시간대(장 전·관망·장중·장 마감), 09:50 1회 알림
│  │  └─ subscriptions.py       실시간 100개 배분(우선순위, 바꿈 최소화)
│  ├─ jobs/
│  │  ├─ scheduler.py           화면 프로세스 안의 시간표(QTimer/asyncio), 장 운영일만
│  │  ├─ premarket.py           08:30 작업
│  │  ├─ intraday.py            09:00~15:30 루프(순위·풀 조회·공시·뉴스·수급·스냅샷)
│  │  ├─ close.py               15:40 마감 저장
│  │  ├─ nightly.py             20:30 일봉 추가, 지표 미리 계산, 후보 풀, 뉴스 삭제
│  │  ├─ finance.py             `job finance`: DART 재무·감사의견 수집 → 판정 → finance_screen·data/finance_report.csv
│  │  ├─ indicators.py          저장된 봉으로 고가 계단·chart_stats 계산(백필·밤 작업 공통)
│  │  ├─ themes.py              키움 테마 캐시 받기(`job themes`, ka90001+ka90002)
│  │  ├─ backfill.py            최초 설치: 일봉 3년·월봉, 이어받기, fix_series 적용·base 값 유지(지난 3개월 '추정' 캘린더는 다음 단계)
│  │  ├─ regular_close.py       `job regular-close`(과거 한 번), `job base-close`(아침 기준가)
│  │  ├─ disclosures.py         `job disclosures`(그날 공시 전체·분류, --reclassify, 21일 지난 뉴스 삭제)
│  │  └─ daily.py               `job daily`(밤 일봉 갱신, 수정주가가 바뀐 종목 자동 재백필)
│  ├─ app/                      6단계: 화면과 수집을 잇는 층
│  │  ├─ state.py               화면에 넘기는 스냅샷(바꿀 수 없는 값)
│  │  ├─ service.py             주도센터 수집·계산(asyncio, Qt 없음, 테스트 대상)
│  │  ├─ materials.py           (5단계) 공시 60초·뉴스 5분 작업, 중요 판정·코멘트·alerts(Qt 없음)
│  │  ├─ applock.py             data/app.lock: 앱 한 개만, 앱이 켜져 있으면 실시간 여는 스크립트 거부
│  │  └─ worker.py              service를 별도 QThread·asyncio 루프에서 돌리고 시그널로 전달
│  └─ ui/
│     ├─ widgets.py             숫자 형식·색, 창 상태 저장(data/ui_state.json)
│     ├─ main_window.py         탭 4개(지금은 주도센터만), 항상 위·알림·소리 토글, 상태줄(시간대, 마지막 갱신, 테마 캐시 날짜, 실시간 연결)
│     ├─ leader_center.py       시장 요약 띠, 테마 카드, 대장주, 배지, 수급 타임라인, 시간대 안내
│     ├─ three_beat_view.py     3박자 표, 표시 방식 안내, 새 종목 소리
│     ├─ material_feed.py       (5단계) 뉴스·공시 패널(선택 카드·종목), 공시 피드 탭(분류·주도센터 종목만·중요만 보기)
│     ├─ calendar_view.py       월 달력, 날짜 상세, 테마·종목 검색
│     ├─ theme_dict_dialog.py   내 테마 사전 편집
│     └─ models.py              Qt 표 모델, 신호
├─ scripts/
│  ├─ check_kiwoom.py(거래대금 상위·테마), check_watch.py(ka10095 묶음), check_aftermarket.py, check_stock_info.py(ka10001)
│  ├─ check_leading.py(DB 일봉으로 주도 테마 옛 규칙·theme_wide 나란히, 키움 호출 없음)
│  ├─ check_highs.py(저장된 일봉으로 2년·상장 이후 최고가), check_themes.py(테마 캐시·상위 30 중 테마 없는 종목), check_market.py(ka20001·ka10051), check_token_session.py(같은 앱키 토큰·WS 중복)
│  ├─ check_watch.py(ka10095 배치 크기), check_investor.py(ka10051/10065/90005), check_ws.py(0B/0J 100개)
│  ├─ check_dart.py             DART 키·계정명 확인, 삼성전자·관리종목·사유별 탈락 예시 숫자(DART 사이트와 비교)
│  └─ check_naver.py            상위 10개 출력 → 영웅문과 비교
├─ tests/
│  ├─ fixtures/                 API별 가짜 응답 JSON(명세 예시 + 실제 응답 일부)
│  ├─ test_parse.py, test_client.py(간격·재시도·kt 차단), test_highs.py, test_golden_cross.py
│  ├─ test_themes.py, test_three_beat.py, test_finance.py, test_dart_client.py, test_jobs_finance.py, test_redact.py, test_material.py, test_comment.py, test_disclosure.py, test_naver.py, test_materials_service.py
│  └─ test_store.py, test_subscriptions.py, test_jobs_*.py(가짜 시계)
├─ docs/ spec.md, design.md
└─ data/ (market.db, kiwoom.lock), logs/      ← git 제외
```

## 2. SQLite 테이블 (data/market.db)

공통: 날짜는 `YYYY-MM-DD`, 시각은 KST ISO 문자열(`2026-12-07T09:50:00+09:00`), 금액은 원 단위 INTEGER, 등락률은 % REAL. WAL 모드.

### 2.1 기준 정보
| 테이블 | 컬럼 | 키·비고 |
| --- | --- | --- |
| stocks | code, name, market(KOSPI/KOSDAQ/OTHER), market_code, kind(common/preferred/spac/etf/etn/reit/infra/fund/other), listed_dt, list_count, state, audit_info, order_warning, up_name, company_class, is_managed, updated_at, active | PK code. ka10099로 갱신(아침 `job stocks`). state·auditInfo에 '관리종목'이면 is_managed=1. 3박자·주도센터 대상은 kind=common이고 active=1(7장 4번 기준). active: 마지막 목록에 없으면 0(상장폐지 등, 목록이 1,000줄 미만인 비정상 응답이면 안 바꿈) |
| corp_map | code, corp_code, corp_name, modify_date, updated_at | PK code. DART corpCode.xml(data/dart/corpCode.zip)을 주 1회(`dart.corp_code_refresh_days` 7일) 받아 stock_code 있는 회사만 통째로 바꿈 |
| themes | theme_cd, name, stock_cnt, updated_dt | PK theme_cd. ka90001 |
| theme_members | theme_cd, code, updated_dt | PK(theme_cd, code). 장 전 1회 캐시 |
| my_theme_dict | id, code, theme_name, action(assign/exclude), memo, updated_at | 내 테마 사전. assign 줄의 theme_name들이 **내 테마 목록**. exclude = 그 키움 테마에서 뺌 |
| theme_links | kiwoom_name, action(link/hide), my_theme, memo, updated_at | PK kiwoom_name(키움 테마 142개 이름이 모두 달라 이름으로 연결). 키움 테마 → 내 테마 연결 또는 숨김. 내 테마와 이름이 같은 키움 테마는 표에 없어도 자동 연결 |
| classify_needed | dt, code, name, first_seen, best_rank, max_chg, value_krw, hint | PK(dt, code). 그날 거래대금 상위 30(등락률 무관)에 들었는데 내 테마(직접·연결)가 없던 종목. 30초 순위마다 upsert(best_rank 최소, max_chg 최대). hint = 키움 테마 또는 업종 |
| close_snapshots | dt, saved_at, src(live/minute), quotes_json, indices_json, flows_json | PK(dt). 그날 15:30 정규장 마지막 값(상위 30·지수·순매수). 장 마감 모드·다음 날 장 전 화면이 쓴다(2026-12-07) |
| close_theme_quotes | dt, code, name, price, change_rate, value_krw, open, base_price, upper_limit | PK(dt, code). 그날 15:30 테마 구성 합집합 정규장 마지막 값(실시간 스냅샷 저장 때 함께, 2026-12-10). 장 마감 모드 theme_wide 판정용, 없으면 일봉 |

### 2.2 시세·지표
| 테이블 | 컬럼 | 키·비고 |
| --- | --- | --- |
| daily_bars | code, dt, open, high, low, close, volume, value_krw, adj_flag, close_ext, close_src | PK(code, dt). 3년치(약 740거래일) 유지, 오래된 것 삭제. `close` = 정규장 종가(판정용), `close_ext` = ka10081 원래 종가(애프터마켓 포함, 지우지 않음). `close_src`: regular(9/14 전, 원래 값 = 정규장), next_day(다음 날 현재가 − pred_pre), base(다음 날 ka10095 기준가), ext(아직 모름: 마지막 봉 또는 저가~고가 밖이라 안 고침). 열을 처음 더할 때 기존 봉은 close_ext = close, 9/14 전 regular / 뒤 ext로 채운다(close_ext가 빈 줄만, 다시 돌려도 같음) |
| monthly_bars | code, dt, open, high, low, close, volume, value_krw | PK(code, dt). 상장 이후 전체 |
| high_ladder | code, level_price, last_dt, source(D 일봉 / M 월봉) | PK(code, level_price). 오늘에서 거꾸로 본 '누적 최고가 계단'. 현재가 P 이상인 가장 가까운 계단의 last_dt로 N년 계산, P가 맨 위 계단보다 높으면 역사적 신고가 |
| chart_stats | code, calc_dt, prev_close, m2, m2_dt, m2_days, near_price(=m2×0.95), ath, ath_dt(상장 이후 최고가), gc_sum_short(직전 4일 종가 합), gc_sum_long(직전 19일 종가 합), gc_price(장중 교차 임계가), gc_prev_below(어제 5일선≤20일선), gc_recent_dt(어제·그제 교차일), vol_avg20, hist_days(완성된 일봉 수), brk_dt·brk_close(최근 돌파 기간 안 첫 돌파일과 종가), brk_peak·brk_peak_dt(그 돌파의 옛 고점), brk_hold_price(유지선 = 옛 고점×0.95), brk_n_years·brk_is_ath(돌파 당시 등급, 기간 안 최고), brk_last_dt, brk_count, kki(0/1), kki_dt, updated_at | PK code. 밤에 계산, 장중엔 읽기만. kki는 주도센터 단계에서 채움. 나중에 더한 컬럼은 Store가 기존 DB에 ALTER TABLE로 넣는다 |
| candidate_pool | trade_dt, code, reason(near_m2/hold/gc_near/theme/condition), priority | PK(trade_dt, code). 밤에 다음 거래일용으로 만듦. hold = 차트① 돌파 유지 종목(chart_stats.brk_dt 있음), 항상 넣는다. 차트① 순서는 `highs.sort_key` |

역사적 신고가 기준: **역사적 신고가는 키움 월봉이 있는 1985년 1월 이후 기준이다.** ka10083 월봉은 1985-01보다 오래된 자료를 주지 않아서(삼성전자·현대차 확인, 2026-12-06), 1985년 전에 상장한 종목은 1985년 이후 최고가를 넘으면 '역사적 신고가'로 표시된다. N년 신고가의 N도 1985년 이후 안에서만 센다.

차트① 판정(logic/highs.py `evaluate`, 위에서부터 먼저 맞는 것):
1. **상장 2년 미만**(`short`, 탈락): 완성된 일봉 수(hist_days, 오늘 장중 봉 제외) < `three_beat.min_history_days`(490). 이 구간에서는 돌파일도 생기지 않는다. 예: 950260(상장 75일)은 M2의 95% 이상이어도 탈락.
2. **오늘 돌파**(`break`): 현재가 > M2. N년·역사적 신고가는 고가 계단으로.
3. **돌파 유지**(`hold`): 오늘 포함 최근 `three_beat.recent_break_days`(10)거래일 안에 돌파일이 있고, 현재가 ≥ brk_hold_price. 돌파일 = 그날 종가 > 그날 기준 직전 490거래일 고가 최고값(옛 고점). 밤에는 마지막 완성 봉을 포함한 9개 봉에서 찾는다(다음 거래일까지 10거래일).
   - 기간 안 돌파가 여러 번이면 **첫 돌파**를 대표로 쓴다. 연속 상승에서는 둘째 날부터의 옛 고점이 그냥 전날 고가라서, 실제로 뚫은 저항은 첫 돌파의 옛 고점이다. 첫 돌파의 옛 고점이 가장 낮으므로 '그중 하나라도 유지'와 같다. 표시 등급은 기간 안 돌파 중 가장 높은 것.
   - 돌파 당시 등급은 돌파일 이전 봉(일봉, 그 앞은 월봉)만으로 센다.
   - 예(2026-12-04 종가 → 다음 거래일): 지니언스 돌파 3번(11/30·12/3·12/4) → 첫 돌파 11/30, 옛 고점 45,400(11/25), 유지선 43,130, 역사적 신고가 유지. 엑스게이트 12/4 돌파, 옛 고점 30,550(2026-05-27), 유지선 29,022.5. 둘 다 M2(=12/4 고가)의 95%엔 못 미쳐 이 규칙이 없으면 빠진다.
4. **근접**(`near`): 현재가 ≥ M2 × 0.95. 돌파 유지와 함께 맞으면 돌파 유지로 표시.

표시 순서(`highs.sort_key`, 3박자 리스트에서는 점수 다음 기준):
1. 등급: 역사적 신고가 > N년 신고가(N 큰 순) > 근접. 돌파 유지는 돌파 당시 등급.
2. 같은 등급이면 오늘 돌파 > 돌파 유지 > 근접.
3. 오늘 돌파·근접은 현재가/M2 큰 순, 돌파 유지는 마지막 돌파일이 최근인 순 → 현재가/옛 고점 큰 순.

화면 태그 예: `역사적 신고가 유지 · 12/4 돌파 · 옛 고점 30,550(26-05-27) · 유지선 29,023`, `신고가 근접 · M2 62,400(12/4) 대비 −3.2%`.

골든크로스 통과 조건(두 가지를 모두 만족):
1. 최근 3거래일(오늘 포함) 안에 5일선이 20일선을 아래에서 위로 넘은 날이 있다(전날 5일선 ≤ 20일선, 그날 5일선 > 20일선).
2. 지금도 5일선 > 20일선이다. 교차 뒤 다시 내려간 종목은 탈락.
3. 일봉이 오늘 포함 21개 이상일 때만 판정한다(어제·오늘 모두 20일선이 있어야 교차를 볼 수 있음). 오늘을 뺀 봉이 20개 미만이면 gc_* 값은 비어 있고 골든크로스는 판정하지 않는다.

장중에는 현재가 P를 오늘 종가로 본다. 오늘 5일선 > 20일선 ⇔ (S4+P)/5 > (S19+P)/20 ⇔ P > (S19 − 4·S4)/3 = gc_price (S4=직전 4일 종가 합, S19=직전 19일 종가 합). 따라서
- gc_recent_dt가 있으면(어제·그제 교차): P > gc_price일 때만 통과(조건 2).
- gc_recent_dt가 없고 어제 5일선 ≤ 20일선: P > gc_price이면 오늘 교차로 통과.
- 화면 표시: gc_price가 0 이하(음수)이면 5일선이 이미 충분히 위에 있어 어떤 가격이어도 5일선 > 20일선이다. 경계 금액 대신 **'이미 위(어떤 가격이어도 5일선 > 20일선)'**로 보여 준다(`golden_cross.threshold_text`). 이때도 교차가 최근 3거래일 안에 없으면 골든크로스는 '아님'이다(예: 2026-12-04 지니언스 경계 −21,033원).

### 2.3 재무 (4단계, 2026-12-08 구현)
| 테이블 | 컬럼 | 키·비고 |
| --- | --- | --- |
| financials | code, bsns_year, reprt_code, period_end, rcept_no, fs_div_op, fs_div_bs, revenue, op_income, op_income_prev, net_income, total_equity, capital_stock, fetched_at | PK(code, bsns_year, reprt_code). 보고서 1건 = 1줄, 금액 원. 계정마다 연결(CFS) 우선, 없으면 별도(OFS); 자본총계·자본금은 같은 재무제표 한 벌에서. period_end = 당기 기말일(thstrm_dt). op_income_prev = 사업보고서의 전기 영업이익. 분기·반기 손익은 누적(thstrm_add_amount) |
| audit_opinions | code, bsns_year, rcept_no, opinion_raw, opinion(적정/한정/부적정/의견거절/NULL), going_concern, auditor, fetched_at | PK(code, bsns_year). 사업보고서 당기 행만. rcept_no = 확인한 사업보고서 접수번호(자료 없음(013)이어도 기록해 매주 다시 부르지 않음) |
| finance_screen | trade_dt, code, passed, status(pass/fail/unknown), reasons(JSON) | PK(trade_dt, code). trade_dt = 적용 거래일(장 운영일 15:30 전이면 오늘, 아니면 다음 거래일) |

재무 탈락 판정(`logic/finance.py`, CLAUDE.md '재무 탈락'):
- **영업손실 2년**: 가장 최근 사업보고서(11011) **하나**의 당기·전기 영업이익(같은 보고서의 재작성된 전기 값)이 둘 다 0 미만이면 탈락. **흑자전환 예외(2026-12-08 사용자 결정)**: 그 사업보고서 기말일 **뒤에** 기말이 있는 분기·반기 보고서 중 가장 최근 것(영업이익 있는 것)의 올해 누적 영업이익(thstrm_add_amount, 연결 우선)이 0보다 크면 탈락에서 빼고 warnings에 `turnaround`. 근거는 reasons.interim(report, reprt_code, rcept_no, period_end, op_income_cum, fs)과 CSV interim_* 열. 가장 최근 분기가 누적 적자면 앞 분기가 흑자여도 탈락. '가장 최근'은 bsns_year가 아니라 **당기 기말일**(thstrm_dt)이 가장 늦은 사업보고서 → 결산월이 12월이 아닌 회사(3월·6월 결산)도 같은 규칙이고 company.json(acc_mt)을 부르지 않는다. 표시 연도는 12월 결산 '2025', 아니면 '2026.03'.
- **자본잠식**: 사업·3분기·반기·1분기 보고서 중 자본총계·자본금이 있고 기말일이 가장 늦은 것. 잠식률 = 1 − 자본총계/자본금. 자본총계 < 자본금이고 잠식률 > `finance.capital_impair_min_ratio`(기본 0.0 = 조금이라도 잠식이면)이면 탈락. 자본총계 = 자본금은 통과, 자본총계 ≤ 0은 완전잠식.
- **감사의견**: 최근 사업보고서의 당기 행(bsns_year 문자열에 '당기'). 여러 줄(연결·별도 등)이면 하나라도 비적정이면 탈락(의견거절 > 부적정 > 한정 순으로 표시). 문자열은 '부적정'·'거절'·'한정'·'적정' 포함 여부로 정규화, '-'·빈 값은 확인 불가. 강조사항(또는 특기사항)에 '계속기업'이 있으면 **탈락이 아니라 경고**(reasons.warnings = going_concern, CSV 열). 반기·분기 검토의견은 요청하지 않는다. **감사의견 자료 없음(2026-12-08 사용자 결정)**: 받았는데 당기 의견이 없거나 '-'만 온 종목(현대차·대한항공 등)과 013은 '재무 확인 불가'로 세지 않는다. 다른 항목이 다 통과면 pass, reasons에는 `audit: null`, `note: "감사의견 자료 없음"`(CSV note 열). 이유: 비적정 감사의견은 관리종목·매매정지로 이어져 관리종목 검사가 대신 거른다(첫 실행 감사의견 탈락 38개 중 36개가 다른 사유로도 탈락). 아직 받지 않은 종목만 확인 불가(no_audit). 앞으로 '-'만 온 응답은 opinion_raw '-'로 남긴다(첫 실행분은 013과 구분 없이 '').
- **관리종목**: stocks.is_managed.
- **재무 확인 불가(통과)**: DART 고유번호 없음(외국기업 등), 사업보고서 없음(신규 상장), 영업이익 없음(금융업 등 계정 차이), 자본총계·자본금 없음, 감사의견을 아직 받지 않음. 다른 사유로 탈락하면 탈락이 우선.
- reasons JSON: `{"status","fails":[op_loss_2y|capital_impair|audit|managed],"unknown":[…],"warnings":[going_concern|turnaround],"note","managed","annual":{bsns_year,rcept_no,period_end},"op_income":{"2025":…,"2024":…},"op_fs","capital":{equity,capital,ratio,report,reprt_code,rcept_no,period_end,fs},"audit":{year,opinion,raw,auditor,rcept_no}}`.
- 화면: 주도센터 종목 표 배지 칸에 '재무✕'(빨강), 마우스를 올리면 사유 한 줄(예: `영업손실 2년(2025 −120억, 2024 −80억, 연결) · 자본잠식 12.0%(2026 3분기, …)`). 대장주가 탈락이면 카드에도 배지, 카드 툴팁에 사유(QLabel 안 span의 title은 보이지 않아서). 앱은 시작할 때 가장 최근 trade_dt의 판정을 읽는다.

### 2.4 장중·기록
| 테이블 | 컬럼 | 키·비고 |
| --- | --- | --- |
| intraday_snapshots | ts, rank, theme_key, theme_name, member_cnt, up5_cnt, value_sum_krw, leader_code, leader_chg, is_leading | PK(ts, rank). 10분마다(하루 약 40건 × 상위 테마) |
| daily_themes | trade_dt, rank, theme_key, theme_name, member_cnt, up5_cnt, value_sum_krw, leader_code, leader_chg, leader_value_krw, is_leading, is_estimated | PK(trade_dt, theme_key). 15:40 저장, 추정분은 is_estimated=1 |
| daily_stocks | trade_dt, code, chg_pct, value_krw, theme_key, tags(대장/끼/3박자/신고가/골든크로스, 쉼표 구분), is_estimated | PK(trade_dt, code) |
| beat_results | trade_dt, code, score, c1(near/hold/break/NULL), n_years, is_ath, m2, m2_dt, c2_gc, c3_vol, material, bad_only, first_seen_at, last_seen_at, final(0/1) | PK(trade_dt, code). 장중 변할 때 upsert, 15:40 final=1 |
| disclosures | rcept_no, corp_code, code(stock_code), corp_name, corp_cls, report_nm, rcept_dt, flr_nm, rm, first_seen_at, seen_src(live/startup/night/manual), category(good/bad/hold/none), rule, correction, status, periodic, detail(JSON) | PK rcept_no. **유가·코스닥 공시를 universe 밖까지 모두 저장**(쪽 넘김 계산용), 판정·화면은 stocks와 join해 universe만. first_seen_at은 처음 본 값 유지. 계속 보관 |
| news | id, code, title, link, pub_at, fetched_at | UNIQUE(code, link). 요약(description)은 저장 안 함. fetched_at 21일 지나면 앱 시작·밤 작업이 삭제 |
| alerts | rcept_no, code, created_at, kind(good/hold/bad/status), important, reasons(JSON: visible/contract/dilution/status), comment, notified, muted | PK rcept_no(같은 공시 한 번만). 우리 종목의 none 아닌 공시마다 판정·코멘트 기록 |
| finance_refresh | code, rcept_no, report_nm, queued_at, done_at | PK code. 정기공시를 본 종목 → 밤 `job finance --queued` |
| market_flows | ts, market, index_value, index_chg, foreign_krw, inst_krw, indiv_krw, program_krw | PK(ts, market). 5분마다 + 15:40 최종 |
| supply_marks | trade_dt, slot(09:50/11:00/13:00/15:20), investor(foreign/inst), rank, code, net_krw | PK(trade_dt, slot, investor, rank) |

### 2.5 운영
| 테이블 | 컬럼 | 키·비고 |
| --- | --- | --- |
| api_usage | day, source(kiwoom/dart/naver), count | PK(day, source). 한도 확인과 상태줄 표시. DART는 보내기 전에 1 올리고 `dart.daily_limit × stop_ratio`(10,000)를 넘으면 멈춤(2026-12-08) |
| job_runs | id, job, trade_dt, started_at, finished_at, status, message | 작업 성공·실패 기록(같은 날 중복 실행 방지) |
| backfill_progress | code, daily_rows, monthly_rows, first_daily_dt, first_monthly_dt, done_at, error, attempts, updated_at | PK code. 종목별 백필 완료 기록. done_at이 있는 종목은 다시 실행할 때 건너뛴다(이어받기) |

## 3. 하루 일정

장 운영일만 돈다: 평일이면서 config `market.holidays`(YYYY-MM-DD 목록)에 없는 날(`logic/session.py`). **목록이 비어 있으면 휴장일도 평일이면 장이 열린 것으로 판단하므로** 해마다 KRX 휴장일을 넣는다(2026-12-25, 2026-12-31, 2027-01-01 입력됨). 모든 키움 호출은 client.py 간격 규칙을 따른다.

### 장 전 08:40 (`job base-close`, 약 30초, 2026-12-07 추가)
- 보통주 전체를 ka10095로 100개씩(약 26회) 받아, 응답 `dt`가 오늘이고 DB 마지막 봉이 이전 거래일이며 기준가가 그 봉 저가~고가 안이면 그 봉의 `close`를 기준가(= 정규장 종가)로, `close_src=base`. 바뀐 종목만 지표를 다시 계산하고 지니언스·엑스게이트 차트① 판정을 출력.
- 모든 행의 dt가 오늘이 아니면 아무것도 바꾸지 않고 '09:00 뒤에 다시 실행' 안내와 함께 exit 2. 범위 밖(권리락 등 기준가 조정)은 바꾸지 않고 data/regular_close_issues.csv로 보고. 같은 날 다시 돌려도 결과가 같다.
- **순서**: 월요일 밤 `job daily`가 월요일 봉을 넣어야 화요일 아침 base-close의 '마지막 봉 = 이전 거래일' 조건이 맞는다.
- 참고(2026-12-07 07:xx 실측): 장 전에도 ka10081은 오늘 날짜 봉(거래량 0, 전일대비 0, 종가 = 기준가)을 미리 준다. 그래서 그 시각 뒤 ka10081로 계산한 next_day 값도 기준가와 같다.
- base-close는 08:25에도 오늘 기준가가 나와 있었음(2026-12-07). ka10095 `dt`가 그 시각에 이미 오늘이었다.
- **장 마감 스냅샷 비교**: 이전 거래일의 close_snapshots가 있으면 스냅샷 종목별 15:30 값과 오늘 기준가(= 그날 정규장 종가)를 비교해 다른 종목만 출력한다(DB는 바꾸지 않음). 같으면 'N종목 모두 기준가와 같음' 한 줄. ka10080 15:30 봉(src=minute)과 실시간(src=live)이 정규장 종가와 맞는지 매일 아침 확인하는 용도.

### 장 전 08:30 (`job premarket`, 작업 스케줄러가 08:25에 실행, 약 2~3분)
1. 토큰 발급(au10001).
2. 종목 목록 갱신: ka10099(코스피 0, 코스닥 10) → stocks, 관리종목 표시.
3. 테마 캐시: ka90001(전체) → themes, ka90002 × 테마 수 → theme_members. 장중에는 다시 부르지 않는다.
4. 재무 탈락 목록: financials·audit_opinions·stocks로 finance_screen 작성(DART는 부르지 않고 저장된 값만 씀. DART 갱신은 `job finance`). → 2026-12-08부터 auto morning의 ①②(`job stocks` → `job finance --screen-only`)가 한다.
5. 밤 사이 공시: 앱이 시작할 때 직전 거래일~오늘 list.json 전체 쪽(seen_src=startup, 알림 없음) → disclosures, 분류(5단계 구현).
6. 오늘 후보 풀(candidate_pool) 확정, 재무 탈락 종목 제거.
7. 화면 프로세스 자동 실행(작업 스케줄러, 08:40).

### 주도센터 창 (`python -m goldkey run`, 6단계 구현)

- 시작: 종목 목록이 비면 ka10099, 테마 캐시는 없거나 오늘 것이 아니고 장중이 아니면 ka90001+ka90002로 다시 받는다(장중에는 어제 캐시를 그대로 쓰고 상태줄에 캐시 날짜 표시).
- 장중(장 운영일 09:00~15:30): ka20001×2·ka10051×2·ka10032로 첫 화면 → WebSocket 0J(001·101)·0B(상위 30+대장주, 98개 이내) 구독. 체결이 오면 시세를 바꾸고 200ms(`ui_batch_ms`)마다 다시 묶어 화면에 보낸다. ka10032+ka10095(시가·기준가) 30초, ka10051 5분. 순위가 바뀌면 REG/REMOVE 차이만 보낸다. 09:50 '수급 확인' 알림 1회.
- 장이 닫힌 시간(08:00 전·15:30 뒤·주말·휴장일): WebSocket을 열지 않고 REST로 마지막 거래일 값을 `closed_poll_min`(5분)마다 받는다. 상태줄 '장 마감 · 마지막 거래일 M/D 기준'. 갭은 배지 대신 표에 '갭 +x.x% 출발'로만.
- **테마 배정은 내 테마 목록 중심(2026-12-07)**: 종목마다 앞 단계에 하나라도 있으면 그 단계만 쓴다. ① 내 테마(assign) → ② 내 테마에 연결된 키움 테마(theme_links link 또는 이름 같음) → ③ 연결 안 된 키움 테마(`leader.theme_source: my_first`일 때만, 숨김·exclude 제외, 카드에 '키움' 배지) → ④ 업종 → ⑤ 테마 없음. `my_only`면 ③을 건너뛴다. ①②는 같은 `my:이름` 카드로 합쳐진다. 한 단계 안에 여러 테마면 함께 오른 종목 수 → 합산 거래대금 → 키 순. 종목 표 테마 칸에 '(연결)'·'(키움)' 표시.
- 업종(stocks.up_name) 카드 '업종: OOO'(`leader.sector_cards`)는 단위가 커서(IT 서비스 258종목) **주도 판정·알림·'쉬는 날' 판정에서 기본으로 뺀다**(`leader.sector_can_lead: false`, 써 본 뒤 켬).
- **분류 필요**: 거래대금 상위 30(등락률 무관) 중 ①②가 아닌 종목을 그날 날짜로 classify_needed에 쌓는다(장중 30초마다, 장 마감 모드는 마지막 거래일 순위로 한 번). **장 전 빈 순위(2026-12-07)**: 장 전에는 ka10032가 오늘 날짜로 값이 모두 0인 행을 준다. 거래대금 합이 0이거나 상위 행이 모두 0이면 그 응답은 버린다. 장 전·장 마감 모드에서는 마지막 거래일 일봉 DB로 상위 30을 만들고(상태줄 '마지막 거래일(M/D) · DB 기준'), 분류 필요는 그 일봉 날짜로 쌓으며 알림은 내지 않는다. 장중에는 그 회차만 건너뛴다. 앱 시작 때 값이 모두 0인 분류 필요 줄을 지운다. 오른쪽 아래 탭 [뉴스·공시 | 분류 필요 (N)]에서 오른쪽 클릭 '내 테마에 넣기…'(넣으면 바로 다시 묶고 목록에서 빠짐), [CSV 내보내기]. 키움 카드 오른쪽 클릭: '내 테마에 연결…', '숨기기'. [내 테마 사전] 창은 [종목→내 테마]·[키움 테마 연결](142개, 연결·숨김·해제, CSV) 두 탭.
- **테마 CSV는 모두 data/themes/ 아래(git 제외, 인포스탁 자료는 개인 용도)**: `my_themes.csv`(`job mythemes import|export [경로] [--replace]`, 테마 칸이 빈 줄은 오류가 아니라 '건너뜀'), `theme_links.csv`(`job themelinks import|export [경로] [--replace]`, 형식 `키움테마,내테마,동작(연결/숨김),메모`, 캐시에 없는 키움 테마명·동작 오류·중복은 줄 번호로 오류), `unclassified_YYYYMMDD.csv`(`job unclassified export [--date]`, my_themes 형식에 테마 칸 비움, 메모에 종목명·최고순위·최고등락률·힌트 → 채워서 `job mythemes import`). 프로그램은 네이버·인포스탁 사이트를 자동으로 긁지 않는다(약관).
- 내 테마 사전은 CSV로 한꺼번에 넣고 뺄 수 있다: `job mythemes import|export 파일.csv [--replace]` 또는 [내 테마 사전] 창의 [CSV 가져오기/내보내기](미리보기: 추가·이미 있음·오류 줄 번호). 형식 `종목코드,테마,동작,메모`(종목명도 됨, 동작 넣기/빼기, UTF-8·BOM·CP949).
- **개장 직후(2026-12-07)**: 09:00:02 ka10032는 장 전 값(이수페타시스 2위 3.8억 등)을 줬다. `schedule.rank_start`(09:01) 전에는 ka10032를 부르지 않고 마지막 거래일 값(스냅샷 또는 DB)을 유지하며, 오늘 분류 필요·알림이 없다. 09:01 뒤에도 보통주 상위 30 거래대금 합이 `leader.rank_min_sum_krw`(100억) 미만이면 그 회차를 건너뛴다. 실시간(0B·0J)은 오늘 순위를 처음 쓴 뒤에 시작한다.
- **대장주(2026-12-07)**: 등락률 큰 순 → 거래대금 큰 순. 등락률이 `leader.limit_up_chg`(29.5%) 이상인 상한가끼리는 같은 등락률로 보고 거래대금이 큰 쪽이 대장(파이오링크 +30.00% 131억 < 한국정보인증 +29.93% 2,462억).
- **장 마감 화면(2026-12-07)**: 15:30 뒤 ka10032 등락률은 애프터마켓 가격 기준이라 장 마감 모드에서는 ka10032 값을 화면에 직접 쓰지 않는다. 순서: 그 거래일 close_snapshots → (없고 오늘 15:31 뒤면) 만들기 → 일봉 DB 상위 30.
  - A(src=live): 앱이 15:30에 켜져 있으면 `schedule.close_grace_sec`(60초) 동안 실시간을 더 받아 종가 단일가 체결을 반영하고(체결 시각 15:31:00 이후 틱은 버림) 상위 30·지수·순매수를 저장한 뒤 실시간을 끈다.
  - B(src=minute): 15:30 뒤에 처음 켰으면 ka10032 1회로 순서만 받고, 종목마다 ka10080(1분봉, 수정주가)에서 체결시간이 오늘 15:30:00 이하인 마지막 봉의 현재가·전일대비로 정규장 종가·등락률을 만든다(약 30회). 거래대금은 ka10032 값이라 애프터마켓이 섞인다(상태줄 표시). 시가·기준가는 ka10095.
  - 상태줄: '장 마감 · 15:30 장 마감 값(M/D)'(B면 '· 거래대금은 애프터마켓 포함').
- **장 전 지수·순매수(2026-12-07)**: 장 운영일 09:00 전에는 ka20001 등락률 +0.00%, ka10051 순매수 0억이 온다. 이전 거래일 close_snapshots가 있으면 그 지수·순매수를 '(M/D)'와 함께, 없으면 '장 시작 전'으로 표시. 장 전 순위도 이전 거래일 스냅샷을 먼저 쓴다(그 시각 DB 종가는 base-close 전이면 애프터마켓 값).
- **주도 테마 theme_wide(2026-12-10, 6-2단계, `leader.rule`)**: 상위 30 안 몇 종목이 아니라 테마 **전체 구성 종목**으로 판정한다.
  - 구성: 테마 구성 합집합(키움 theme_members + 내 테마 assign, 보통주 673종목)을 위 배정 규칙(①②③, 업종 없음)으로 뒤집음. 여러 내 테마에 든 종목은 각 테마에 모두 넣고, 종목 표 테마 칸에는 그날 가장 강한 테마 하나(주도 > R > V, 칸 툴팁에 전부).
  - 계산 대상: 거래정지(stocks.state) 아님, 거래대금 > 0. n, V(합산 거래대금), M(V / 직전 `avg_value_days` 20거래일 평균 거래대금 합, 평균 없는 새 종목은 양쪽에서 뺌; 일봉 거래대금은 애프터마켓 포함이라 장중 M은 조금 낮다), R(거래대금 가중 등락률, 한 종목 ≤ `theme_weight_cap` 25%, 넘친 몫은 나머지에 비례로 다시 나눔, 상한 × n < 1이면 같은 가중치), B(상승 비율), S5(+`leading_chg` 이상), 상한가 수(현재가 ≥ 상한가, 없으면 등락률 ≥ 29.5).
  - 주도: n ≥ `lead_min_n` 4, R ≥ `lead_r` 3.0, B ≥ `lead_b` 0.6, S5 ≥ `lead_s5` 2, V ≥ `lead_v_krw` 1,000억. 카드 툴팁에 미달 항목.
  - 대장: 대장주 규칙 중 거래대금 ≥ `leader_min_value_krw` 100억. 없으면 등락률 1위 + '100억 미만' 배지.
  - 겹침 묶기(`merge_overlap`): 대장이 같고 +5% 종목이 작은 쪽 S5의 절반 이상 겹치면 카드 하나로. 남는 카드는 주도 먼저, 그다음 V 큰 쪽(주도 아닌 큰 테마 '코스닥_라이징스타'가 주도 '반도체_시스템반도체'를 삼키지 않게). 나머지 이름은 '같이 움직인 테마'. max_cards에서 한 자리.
  - 카드 순서: 주도 → R ≥ 0(`card_sort` value=V / multiple=M) → R < 0, `max_cards` 12. 업종 카드 없음(테마 없는 상위 종목은 '테마 없음'·'분류 필요'에만). 카드를 누르면 표에 테마 전체 구성(상위 30 밖 순위 '-', 거래정지 회색).
  - 시세: 장중 ka10032 다음 합집합을 ka10095 `watch_batch` 100개씩(7회) 30초마다, 실시간 틱은 합집합에도 반영. 한 번도 못 받으면 지난 거래일 값과 섞지 않고 상위 30만. 장 전·장 마감은 close_theme_quotes → 없으면 그날 일봉(상태줄 '테마 지표는 M/D 일봉').
  - 중요 공시 ①·뉴스 대상(`visible_codes`): 카드 대장 + 주도 테마마다 등락률 상위 `alert.visible_per_theme` 5 + 거래대금 상위 30. 테마 전체로 넓히지 않는다(알림·소리 과다).
  - top30(옛 규칙)으로 바꾸면 위 +4% 묶기 그대로(업종 카드 포함). 카드 지표는 카드에 든 종목으로 계산해 보인다.
- 주도 테마가 없으면 '쉬는 날'을 크게 표시. 주도 테마가 새로 생기거나 없어지거나 대장주가 바뀌면 알림·소리(`alert_cooldown_sec` 60초 안 같은 내용은 다시 안 알림, 상단 토글로 끔).
- 창 크기·위치·항상 위·알림·소리 토글은 `data/ui_state.json`.

### 장중 09:00~15:30 (화면 프로세스의 intraday 루프)
| 주기 | 할 일 | 호출 |
| --- | --- | --- |
| 실시간 | 0B 체결 → 현재가·누적거래량·거래대금 갱신 → 3박자 조건과 테마 대장 즉시 재계산, 화면 갱신 | WebSocket(종목 98 + 지수 2) |
| 실시간 | 0J 코스피(001)·코스닥(101) 지수 | WebSocket |
| 30초 | ka10032 거래대금 상위 → ETF 등 제외 후 30위 → 테마 묶기, 주도 판정, 대장 변경 알림 | REST |
| 30초 | 구독 못 한 후보 풀 종목 현재가: ka10095에 종목코드를 `|`로 묶어 조회 | REST |
| 30초 | 구독 재배분(subscriptions.py): 주도 테마 대장·구성 → 3박자 점수 높은 순, 자주 바뀌지 않게 여유폭 둠 | WebSocket REG/REMOVE |
| 1분 | DART list.json(오늘, 최신순 1쪽) → 새 rcept_no만 저장, 처음 본 시각 기록, 분류, 악재 표시 | DART |
| 5분 | 네이버 뉴스: 점수 1점 이상 후보(최대 config 값, 기본 150)를 종목명으로 검색 → 제목·링크·시각 저장 | 네이버 |
| 5분 | 시장 요약: ka10051(코스피·코스닥) 투자자별 순매수, ka90005 프로그램 매매 | REST |
| 10분 | 주도 테마 순위 스냅샷 → intraday_snapshots | DB만 |
| 9:50, 11:00, 13:00, 15:20 | ka10065 외국인(9000)·기관계(9999) 순매수 상위 → supply_marks, 화면 표시 | REST |
| 시각 | 9:00~9:30 '관망 구간', 9:50 '수급 확인' 알림, 주도 테마 없으면 '오늘은 쉬는 날' | 없음 |
| 선택 | 영웅문 조건검색(ka10171 목록 → ka10173 실시간)으로 편입 종목을 후보 풀에 추가 | WebSocket |
| 클릭 시 | 테마·종목 선택 → 뉴스 즉시 검색(5분 캐시) | 네이버 |

### 마감 후 15:40 (화면 프로세스, 꺼져 있으면 `job close`가 대신)
1. ka10032 마지막 조회 + 후보 풀 ka10095 마지막 조회로 당일 확정값.
2. daily_themes(상위 테마·대장주), daily_stocks(태그 포함), beat_results final=1 저장.
3. market_flows 최종(ka10051, ka90005).
4. WebSocket 구독 모두 해지, 알림 끔.

### 밤 20:30 (`job daily`, 약 13분, 2026-12-07 구현)
- 평일 20:10(`backfill.bar_complete_after`) 뒤: 보통주마다 ka10081 1쪽 → DB에 없는 날짜 봉만 추가(옛 봉은 지우거나 통째로 바꾸지 않음) → 받은 쪽 안에서 전날까지 ext 봉을 next_day로(base·regular는 그대로, 범위 밖은 보고) → 바뀐 종목 지표 다시 계산 → job_runs 기록.
- 20:10 전에 돌리면 오늘 봉은 넣지 않는다. 이미 있는 날짜의 원래 종가가 close_ext와 다르면(수정주가 변화: 권리락·분할·병합) 그 종목은 끝에 `run_backfill(codes, redo=True, refresh_list=False)`로 일봉 3년·수정 전 1쪽·월봉·고가 계단·chart_stats를 다시 받는다(한 번에 `backfill.adj_redo_max` 20개, 넘친 것은 `job backfill --codes … --redo --no-list` 안내, 2026-12-10. 계기: 액트로 290740 12/10 1:1 무상증자 권리락). 일봉이 없는 종목(새 상장)은 끝에 `run_backfill(codes, refresh_list=False)`로 일봉 3년·월봉·고가 계단·chart_stats까지 받는다(한 번에 `backfill.new_listing_max` 50개, 종목당 키움 약 4회, 2026-12-08). 그 전에는 '백필 필요'로 출력만 했다. 끊기면 다시 실행(이미 목표일 봉이 있는 종목은 건너뜀, `--redo`). 월봉은 받지 않는다(월초에 지난달 월봉 다시 받기는 다음 단계).
- 시간: 2,570회 × 약 0.3초 = 약 11~13분(12/7 regular-close 실측 2,584회 13.0분) + 지표 약 6초.
- 아래 `job nightly`(ka10095 26회 방식)는 정규장 종가를 고치지 못해 쓰지 않는다(계획만 남김).
- **실패 재시도(2026-12-08)**: 12/7 밤 시작 직후 1분 동안 네트워크 오류(ReadError)로 203종목이 빠졌다. 첫 바퀴가 끝나면 실패 종목을 10초 뒤 한 번 더 받고, 그래도 실패하면 '실패 종목 K개: 코드 이름 이유'를 출력한다(rc 2).

### 재무 수집 (`job finance [--codes …] [--screen-only] [--full-audit]`, 2026-12-08 구현)
- 대상: 보통주(active). ① corpCode(7일보다 오래됐을 때만) → corp_map ② 주요계정 100개씩 × `logic/finance.request_plan`(사업보고서 올해·작년·재작년 + 3분기·반기·1분기 올해·작년 = 9종; 1~3월에 12월 결산 회사의 직전 사업보고서가 재작년 bsns_year라서) ③ 감사의견: 처음(표가 빔)·`--full-audit`이면 전체, 그 뒤엔 최근 사업보고서 rcept_no가 audit_opinions.rcept_no와 다른 종목만 ④ 판정 → finance_screen, `data/finance_report.csv`(탈락 → 확인 불가 → 통과 순), 요약 출력.
- `--screen-only`: DART 호출 없이 DB만으로 ④(아침 자동 실행). `--codes`: 그 종목만 다시 판정하고 같은 날 다른 종목 판정은 남김.
- 하루 멈춤선(10,000)·status 020이면 받은 것까지로 판정하고 rc 2. 연속 5번 오류면 멈춤. 다시 실행하면 감사의견은 남은 종목만 받는다.
- **첫 실행(2026-12-08 22:44, 2,570종목)**: DART 2,763회(corpCode 1 + 주요계정 26묶음 × 9 = 234 + 감사의견 2,528), **10.1분**, 실패 0. 주요계정 20,074건(사업보고서 2025 기준 약 2,530종목).
  - 결과(적용 거래일 12/9): 통과 1,678 · **탈락 709** · 재무 확인 불가(통과) 183.
  - 탈락 사유별(중복 포함): 영업손실 2년 626, 자본잠식 84, 감사의견 비적정 38, 관리종목 191. 그 사유 하나로만: 영업손실 475, 자본잠식 11, 감사의견 2, 관리종목 56.
  - 확인 불가: 감사의견 없음 78(현대차·대한항공처럼 DART가 '-'로 줌, 4장), 영업이익 없음 61(금융업 등), 사업보고서 없음 42(신규 상장), 자본총계·자본금 없음 6. 계속기업 경고 13.
  - **다시 판정(2026-12-08 23:2x, `--screen-only`, 흑자전환 예외·감사의견 자료 없음 반영)**: 통과 **1,848** · 탈락 **613** · 확인 불가 **109**. 탈락 사유별(중복 포함): 영업손실 2년 508, 자본잠식 84, 감사의견 38, 관리종목 191(하나로만: 379·15·2·70). 흑자전환 118(그중 통과 96, 예: 한화솔루션 2026 3분기 누적 +4,896억, 펄어비스 +3,004억, 엘앤에프 +1,116억). 감사의견 자료 없음(note) 113. 확인 불가: 영업이익 없음 61, 사업보고서 없음 42, 자본총계·자본금 없음 7.
  - check_dart.py 예시(DART 사이트와 비교용): 삼성전자 통과(2025 영업이익 43.6조·2024 32.7조, 연결), 다이나맥(000040) 관리종목 + 영업손실(−29억·−49억), 성창기업지주(000180) 영업손실(−69억·−73억), DKME(015590) 자본잠식 0.1%(2026 3분기 자본총계 1,333.9억 < 자본금 1,334.9억), 삼보산업(009620) 감사의견 한정(2025).
- 이후 주간 실행: 약 235회 + 새 사업보고서 종목 수(평소 0~수십, 3~4월 최대 약 2,500), 1~10분.

### 매일 자동 실행 (`python -m goldkey auto morning|night`, 2026-12-08)
- 맥은 launchd LaunchAgent(`deploy/macos/`, install.sh·uninstall.sh·README.md), 윈도우는 같은 명령을 작업 스케줄러에 등록할 예정.
- **아침(평일 08:10)**: 장 운영일(주말·`market.holidays` 제외)이면 (2026-12-08 추가: ⓐ `job stocks` 종목 목록 ka10099 — 12/6 뒤로 한 번도 갱신되지 않았던 문제, 관리종목·새 상장 반영, 실패해도 알림만 내고 계속 ⓑ `job finance --screen-only` 재무 판정을 DB만으로 다시) ① `job daily`(밤에 맥이 자고 있어 빠진 전날 봉, 일봉 없는 새 종목 백필) ② `job base-close`(rc 2 = 아직 오늘 기준가 없음이면 `auto.base_close_retry_min` 5분마다 `auto.base_close_until` 08:55까지; 못 하면 알림) ③ 주도센터 앱 `run --auto`로 프로세스를 바꿈(exec). 이미 앱이 켜져 있거나 15:30 뒤면 앱은 띄우지 않는다.
- **밤(평일 20:30)**: 장 운영일이면 `job daily` → `job disclosures`(그날 공시 전체·분류, 21일 지난 뉴스 삭제, 약 15초) → **그 주 마지막 장 운영일**(다음 거래일이 다음 주: 보통 금요일, 금요일이 휴장이면 목요일)이면 `job finance`(DART 수집·판정, 주간 약 1~2분, 3~4월엔 감사의견이 많아 최대 약 15분), 다른 날은 `job finance --queued`(정기공시를 본 종목만, 없으면 바로 끝). 앞 단계가 실패해도 알림만 내고 다음 단계를 한다(2026-12-10).
- `data/auto.lock`으로 아침·밤 작업이 겹치지 않게 한다(맥이 깨어날 때 놓친 작업이 한꺼번에 돌 수 있음, 뒤에 온 쪽이 `auto.lock_wait_min` 30분까지 기다림).
- 실패(rc≠0, 예외)는 `platform_utils.notify`로 알린다. 로그는 `logs/auto-YYYYMMDD.log`와 `logs/launchd-*.log`.
- **잠들지 않게**: plist가 `caffeinate -d -i -s`(아침, 앱이 떠 있는 동안 화면까지) / `-i -s`(밤)로 감싼다. 앱은 같은 프로세스라 앱이 끝나면 caffeinate도 끝난다. plist `WorkingDirectory`는 프로젝트 폴더(.env·상대 경로).
- **자동 종료**: `run --auto`로 띄운 앱은 장 운영일 `auto.quit_at`(16:00) 뒤 그날 장 마감 스냅샷이 저장됐으면(없어도 30분 더 지나면) 스스로 닫힌다. 맥이 밤새 깨어 있지 않게 하려는 것. 손으로 켠 앱은 닫히지 않는다.
- **배터리에서는 밤 작업 중 잠듦(2026-12-10 pmset 로그)**: 19:53 배터리 Idle Sleep → 20:33:30 DarkWake(Power Nap)에 launchd가 밤 작업 시작, caffeinate가 PreventSystemSleep을 만들었지만 20:34:00·20:34:09에 'Maintenance Sleep'으로 다시 잠듦 → 20:49:46 DarkWake, 20:50:26 키보드로 깨어남. 그래서 첫 ka10081이 17분 멈췄다가 깨어난 뒤 ReadTimeout. `caffeinate -s`는 전원 어댑터에 연결됐을 때만 효과가 있고 `-i`는 DarkWake의 Maintenance Sleep을 막지 못한다. 밤 작업 시각에는 전원을 연결해 둔다.
- **pmset**: `sudo pmset repeat wakeorpoweron MTWRF 08:08:00`(깨우기는 하루 한 번만 가능). 20:30에 맥이 자고 있으면 밤 작업은 깨어난 뒤 돌고, 아침 ①이 빠진 봉을 채운다(약 13분). 전원 연결 시 자동 잠자기 방지를 켜 두면 20:30 작업이 제시간에 돈다.

### 재료: 공시·뉴스 (5단계, 2026-12-10 구현)
- **앱 작업 스레드**(`app/materials.py`, MarketService.run 안 별도 asyncio 작업): 시작 때 직전 거래일~오늘 전체(seen_src=startup) → `material.poll_sec` 60초마다 오늘 새 공시(seen_src=live). 앱이 켜져 있는 동안 계속(auto는 16:00 종료).
- **시작 때 장 마감 뒤 공시(2026-12-10)**: 밤 `job disclosures`·시작 수집이 먼저 저장한 공시는 '새 공시'가 아니라 alerts가 안 생겼다. 이제 주도센터 문맥(첫 순위, 최대 180초 기다림)이 준비되면 재료 기간(전 거래일 15:30 이후) 우리 종목 공시(none 제외) 중 alerts가 없는 것에 중요 판정·코멘트를 만들고(개별 알림·소리 없음), 그중 중요한 것이 있으면 요약 알림 1번 "장 마감 뒤 중요 공시 N건: 종목 제목, …(최대 5개, 외 N건)"(소리는 가장 무거운 종류 1번: 상태 > 악재 > 보류 > 호재, `alert.hours` 안일 때). 요약에 넣은 것은 notified=1. 화면은 공시 피드를 '장 마감 뒤만'(전 거래일 15:30 ~ 오늘 09:00)·'중요만 보기'로 연다. 공시 피드는 오늘 접수분이 아니라 재료 기간 전체(전 거래일 15:30 이후)를 보여 주고, 오늘이 아닌 시각은 MM/DD를 붙인다.
- **쪽 넘김**: list.json은 최신 먼저지만 **rcept_no 순서가 아니다**(2026-12-10 실측: 거래소 …80…·…90…와 금감원 …00…가 섞이고, 유가 286건 중 78곳·코스닥 311건 중 106곳에서 rcept_no가 거꾸로; 마지막 쪽에 rcept_no 20261209…인데 rcept_dt 20261210인 줄도 있음). 그래서 '처음 보는 rcept_no가 한 쪽에 꽉 차면 다음 쪽' 대신 corp_cls마다 **새 건수 = total_count − 오늘 이미 저장한 건수**를 세고, 그만큼 새 rcept_no를 찾을 때까지 쪽을 넘긴다(상한 `material.max_pages_live` 5, 시작·밤은 `max_pages_all` 30). 못 찾은 수는 상태줄·결과에 '못 받은 N건'.
- **분류**(`logic/material.py`, 규칙은 config `material.rules` 순서대로 첫 일치, 앞의 [기재정정]·[첨부정정] 등은 떼고 correction 표시):
  - none: 결과·상황·변동 보고(소유상황·대량보유·주주명부폐쇄·증권발행실적 등), 정기공시(사업·반기·분기·감사보고서 → finance_refresh)
  - 상태(bad, 상태 알림): 매매거래정지·관리종목·상장적격성 실질심사·불성실공시법인·투자경고/위험/단기과열 지정·투자주의환기종목·상장폐지(‘해제’는 hold)
  - bad: 감사의견 비적정, 공급계약 해지, 감자, 자기주식 처분, CB·BW·EB 발행, 전환청구권 행사(추가상장 포함), 유상증자 주주배정·일반공모
  - good: 공급계약 체결, 자기주식 취득(신탁계약은 상세 API가 달라 숫자 없이 따로), 주식 소각, 특허
  - hold: 무상증자, 유상증자 제3자배정(방식 확인 못 하면 hold), 경영진 변경, 소송, 잠정실적, 배당결정, 투자판단 주요경영사항, 기타 경영사항, 합병·분할·양수도·지분 취득, 조회공시 답변·풍문 해명
  - **제목만으로 모르는 것**: 유상증자 방식(→ piicDecsn ic_mthn), 잠정실적 흑자·적자(→ hold), 배당 증감(→ hold), 감사보고서제출의 의견(제목에 없음, 비적정은 거래소 공시·관리종목으로 잡힘), 소유상황보고서의 매수·매도(→ none), 투자판단 주요경영사항의 내용(임상·허가 등, → hold).
  - 고친 규칙(2026-12-10 실제 분류 보고, 사용자 요청): 매매거래정지 중 병합·분할·액면·전자등록 사유는 none(기술적 정지), 회생절차·파산·재산보전처분·포괄금지명령은 bad 상태 공시, 우선주·종류주를 가리키는 상태 공시는 none, 제목에 '(자회사의 주요경영사항)'·'(종속회사의주요경영사항)'이 붙으면 good·bad → hold·상태 아님(규칙 이름 뒤 '(자회사)', config `demote: true` 규칙). 규칙 형식에 `also`(any와 AND) 추가.
  - 규칙을 바꾼 뒤: `job disclosures --reclassify [--days N]`(DART 호출 없음). 분류가 바뀐 우리 종목 공시의 alerts: 알림이 이미 나간 것(notified=1)은 기록이라 그대로, 안 나간 것은 새 분류로 중요 판정·코멘트를 다시 만든다(none이 되면 지움, 없던 것은 새로 만듦, 알림은 안 냄). 앱 없이 DB로만 만들어 가격은 전일 종가, 오늘 등락·같은 테마 종목·주도 여부는 빠지고, 주도센터에 보였는지는 기존 이유를 이어받는다(2026-12-10).
- **재료 판정**: 전 거래일 15:30 < 공시 시각 ≤ 지금 사이 good·hold 1건 이상 = 재료, good·hold 없이 bad만 = '악재' 배지. 공시 시각 = min(first_seen_at, 접수일 23:59:59), 앱이 직접 못 본 것(startup·night·manual)은 '시각 추정'(사용자 결정 2026-12-10). `material.use_news: true`면 뉴스 1건 이상도 재료(기본 false).
- **중요 공시**(알림 대상, 하나라도 맞으면): ① 주도센터에 보이는 종목(대장주·주도 테마 구성) 또는 거래대금 상위 30 종목의 good·hold·bad ② 공급계약 금액 ≥ 최근 매출 × `alert.contract_sales_pct` 10% ③ 유상증자(신주/증자 전 주식수)·CB·BW 규모 ≥ 시가총액(list_count × 현재가, 없으면 전일 종가) × `alert.dilution_mcap_pct` 10% ④ 주도센터 종목의 상태 공시. 알림은 seen_src=live이고 정정이 아니며 `alert.hours` 08:00~16:00 안일 때만, 같은 공시 한 번(alerts PK). 소리는 종류별(good·hold·bad·status, `alert.sounds`), 음소거는 [소리] 체크·단축키 `alert.mute_shortcut`(알림 배너·기록은 그대로).
- **자동 코멘트**(`logic/comment.py`, AI·외부 API 없음, 사실·계산값만, 금지어는 config 로드 때 막음): ① 핵심 숫자(공시 유형별 틀) ② 테마·주도 여부·대장 여부·같은 테마 3종목 등락·거래대금 ③ 오늘 등락·거래대금·신고가·골든크로스·끼·재무✕ ④ 같은 규칙(·크기 구간) 지난 공시 뒤 다음 날 시가 갭·종가 평균·상승 비율(`comment.past_min_n` 5건 미만이면 '과거 자료 없음'; 과거 공시 채우기는 다음 단계).
- **뉴스**: 5분마다 주도센터에 보이는 종목(상한 `news.max_targets` 60) + 카드·종목 줄을 누르면 그 종목들(종목별 `news.cache_min` 5분 캐시). 키가 없으면 '뉴스: 키 없음', 공시 키가 없으면 '공시: 키 없음'(앱은 정상).
- **화면**: 오른쪽 탭 [뉴스·공시](선택 카드·종목의 재료 기간 공시(분류 색·[정정]·★중요·코멘트)와 뉴스, 링크는 브라우저) [분류 필요] [공시 피드](오늘 universe 공시 최신순, 분류 필터·주도센터 종목만·중요만 보기, 두 번 클릭 DART 뷰어). 배지 '재료'(초록)·'악재'(빨강), 툴팁에 공시 제목. 상태줄 끝에 '공시 HH:MM'·'뉴스 HH:MM · 오늘 N회'.
- **밤** `job disclosures [--date YYYYMMDD]`: 그날 전체 쪽(seen_src night/manual, 알림 없음), 정기공시 → finance_refresh, 21일 지난 뉴스 삭제. 12/10 실측: 597건 7쪽, 상세 57건, DART 64회, 13초.

### 밤 20:30 (`job nightly`, 약 5~10분, 계획)
1. 당일 일봉 추가: 전 종목을 ka10095로 100개씩 묶어 조회(시·고·저·종·거래량·거래대금, 약 26회) → daily_bars. 기준가가 저장된 전일 종가와 다르면(액면분할·증자 등) 그 종목만 ka10081 수정주가로 3년치 다시 받기.
   - 7장 1·2번 확인 결과 이 방식 그대로 쓴다(묶음 최대 100개, 장 마감 후 ka10095 값 = ka10081 일봉). `nightly.daily_source: daily_chart`(ka10081 개별 조회, 약 11분)는 예비로만 둔다.
2. 월초 첫 거래일이면 ka10083 월봉 갱신(해당 월만).
3. 지표 미리 계산: high_ladder, chart_stats(M2, 근접가, 일봉 이력, 최근 돌파 요약·유지선, 교차 임계가, 20일 평균 거래량, 끼). 같은 계산을 `uv run python -m goldkey job indicators [--codes …]`로 키움 호출 없이 다시 돌릴 수 있다(2,570종목 약 5초).
4. 다음 거래일 후보 풀: 재무 통과 ∩ (종가 ≥ M2×0.85 또는 **돌파 유지(brk_dt 있음, reason=hold)** 또는 교차 임계가 ≤ 종가×1.10 또는 최근 3일 교차) + 최근 5일 주도 테마 구성종목. 상한 config(기본 400).
   - **7단계 메모**: 돌파 유지 종목은 M2(= 돌파 뒤 고가)의 90%보다 아래일 수 있다(2026-12-04 안랩 종가 166,400 = M2의 82%, 유지선 130,435). M2 비율로만 고르면 빠져서 실시간 구독에서도 빠지므로, hold는 M2 비율과 상관없이 반드시 넣고 상한에 걸려도 먼저 남긴다.
   - **7단계 메모(조건검색)**: ka10171(CNSRLST)·ka10173(CNSRREQ)은 앱의 `RealtimeClient` 연결 하나에 함께 실어 보낸다. 조건검색용 WebSocket을 따로 열지 않는다(같은 앱키 두 번째 LOGIN은 앞 연결을 끊음, 0장). 다시 접속할 때 0J·0B 구독과 함께 조건검색 등록도 복원한다.
   - 풀 안 차트① 정렬과 구독 우선순위의 차트① 부분은 `highs.sort_key`를 쓴다(역사적 > N년 > 근접, 같은 등급이면 오늘 돌파 > 돌파 유지 > 근접).
5. 뉴스 21일 지난 것 삭제, 3년 넘은 일봉 삭제, VACUUM은 주 1회.
6. 재무 갱신(`job finance`): 주 1회(그 주 마지막 장 운영일 밤, auto night) + 다른 밤은 `job finance --queued`(정기공시(사업·반기·분기보고서, 감사보고서)를 본 종목만, 성공하면 대기에서 뺌. 전체 실행이 성공하면 대기 모두 끝, 2026-12-10).

### 최초 설치 (`job backfill`, 1회, 약 40분)
ka10099 → 보통주(약 2,570종목)마다 ka10081(3년) + ka10083(상장 이후) → 고가 계단·chart_stats 계산을 종목별 한 트랜잭션으로 저장 → (다음 단계) 오늘 테마 구성으로 지난 3개월 날짜별 테마 순위를 거꾸로 계산해 is_estimated=1로 저장 → DART 재무·감사의견 첫 수집.

- 실행: `uv run python -m goldkey job backfill` (시험: `--limit 10` 또는 `--codes 005930,000660`, 다시 받기: `--redo`)
- 중간에 멈추면(Ctrl+C, 오류) 끝난 종목은 남고, 같은 명령으로 다시 실행하면 남은 종목부터 받는다. 연속 5번 실패하면 멈춘다.
- 평일 20:10 전에 돌리면 오늘 일봉은 덜 끝난 값이라 저장하지 않는다(`backfill.bar_complete_after`). 애프터마켓이 20:00까지이고 ka10095 체결시간도 19:59:59로 나와서, 그 전 일봉은 다 끝난 값이 아니다.
- 2026-12-06 10종목 시험: 실패 0, 종목당 키움 4회(일봉 2쪽 + 월봉 1~3쪽)·0.9초 → 전체 약 10,300회·약 40분.

## 4. 사용하는 키움 API

모두 POST, 운영 도메인 `https://api.kiwoom.com`(WebSocket `wss://api.kiwoom.com:10000/api/dostk/websocket`). 헤더 필수값은 공통으로 `api-id`, `authorization`(Bearer 토큰), 연속조회 시 `cont-yn`·`next-key`. 표의 `stex_tp={ex}`와 `stk_cd{ex}`는 0장의 exchange 변환표대로 들어간다(KRX면 stex_tp=1·코드 그대로, 통합이면 stex_tp=3·코드에 `_AL`).

| api-id | 이름 | URL | 필수 입력값(우리가 넣을 값) | 쓰는 곳 | 단위·주의 |
| --- | --- | --- | --- | --- | --- |
| au10001 | 접근토큰 발급 | /oauth2/token | grant_type=client_credentials, appkey, secretkey | 모든 작업 시작 | 응답 expires_dt로 만료 전 갱신 |
| ka10099 | 종목정보 리스트 | /api/dostk/stkinfo | mrkt_tp(0 코스피, 10 코스닥) | 장 전, 백필 | 한 쪽에 전부(코스피 2,489줄, 코스닥 1,837줄). mrkt_tp=0에 ETF·ETN·리츠 등이 섞여 marketCode로 구분. state·auditInfo에 '관리종목' |
| ka10001 | 주식기본정보 | /api/dostk/stkinfo | stk_cd{ex} | DART 재무 없는 종목 보조 | 매출·영업이익·순이익 억원, 최근 한 해치만 있음. 실제 응답은 명세 표 필드와 맞음(명세 응답 예시는 값이 밀려 있음). **상장주식 flo_stk·유통주식 dstr_stk는 실제로 천주 단위**(명세는 천원·1주) |
| ka10080 | 주식분봉차트 | /api/dostk/chart | stk_cd{ex}, tic_scope=1, upd_stkpc_tp=1, base_dt | 장 마감 뒤(앱을 15:30 뒤에 처음 켰을 때) 상위 30 | 체결시간 YYYYMMDDHHmmss, 최근 봉이 앞. 15:30:00 이하 마지막 봉 = 정규장 종가(2026-12-07 추가) |
| ka10081 | 주식일봉차트 | /api/dostk/chart | stk_cd{ex}, base_dt(YYYYMMDD), upd_stkpc_tp=1 | 설치, 수정주가 재수집 | 거래대금 백만원. 한 쪽 600줄 → 3년(약 730거래일)은 2쪽 |
| ka10083 | 주식월봉차트 | /api/dostk/chart | stk_cd{ex}, base_dt, upd_stkpc_tp=1 | 설치, 월초 | 거래대금 **원**(일봉과 다름). 한 쪽 240줄. **1985년 1월 이전 자료는 없음**(삼성전자·현대차 모두 1985-01부터) → 1985년 전에 상장한 종목의 '역사적 신고가'는 1985년 이후 기준 |
| ka10095 | 지정종목 정보 | /api/dostk/stkinfo | stk_cd{ex}(여러 개를 `|`로 구분) | 장중 풀 조회, 마감, 밤 일봉 | 거래대금 백만원. **한 번에 최대 100개**(101개부터 return_code 5 "허용된 요청 개수를 초과[1634]", 다시 시도해도 안 됨). 주식수 stkcnt는 실제로 천주 단위(명세는 1주) |
| ka10032 | 거래대금상위 | /api/dostk/rkinfo | mrkt_tp=000, mang_stk_incls=0, stex_tp={ex} | 장중 30초, 마감 | 거래대금 백만원, flu_rt 부호 % |
| ka90001 | 테마그룹별 | /api/dostk/thme | qry_tp=0, date_tp=1, flu_pl_amt_tp=3, stex_tp={ex} | 장 전 | 과거 날짜 입력 없음(n일 전 기간수익률만) |
| ka90002 | 테마구성종목 | /api/dostk/thme | thema_grp_cd, stex_tp={ex} (date_tp는 선택) | 장 전, 테마 수만큼 | 장중 호출 금지 |
| ka20001 | 업종현재가 | /api/dostk/sect | mrkt_tp(0/1), inds_cd(001/101) | 시작·장 마감 지수, WebSocket 끊겼을 때 대체 | 실제 응답이 명세대로 소수(cur_prc '-5241.55', flu_rt '-5.01'), 거래대금 백만원(2026-12-06) |
| ka10051 | 업종별투자자순매수 | /api/dostk/sect | mrkt_tp(0/1), amt_qty_tp=0(금액), stex_tp={ex} (base_dt 선택) | 시장 요약 5분 | 순매수 **억원**(12/4 코스피 외국인 −9,812억 등, 네 주체 합 ≈ 0). KRX에서 종합 행 inds_cd는 `001`·`101`. 같은 응답의 cur_prc('-524155')·flu_rt('-501')는 ×100 정수라(명세 설명과 다름, 예시와 같음) 쓰지 않고 지수는 ka20001로 받는다(2026-12-06) |
| ka10065 | 장중투자자별매매상위 | /api/dostk/rkinfo | trde_tp=1, mrkt_tp=000, orgn_tp(9000 외국인 / 9999 기관계) | 수급 타임라인 4회 | amt_qty_tp=1(금액)일 때 백만원 |
| ka90005 | 프로그램매매추이 시간대별 | /api/dostk/mrkcond | date, amt_qty_tp=1, mrkt_tp(exchange에 따라 P00101·P10102 또는 P001_AL01·P101_AL02), min_tic_tp=1, stex_tp={ex} | 시장 요약 5분 | 백만원 |
| 0B | 주식체결(실시간) | websocket | trnm=REG, grp_no, refresh=1, data[{item:종목코드{ex}, type:0B}] | 장중 | 10 현재가, 12 등락률, 13 누적거래량, 14 누적거래대금(백만원), 16 시가 |
| 0J | 업종지수(실시간) | websocket | trnm=REG, grp_no, refresh=1, data[{item:001/101, type:0J}] | 장중 | 100개 한도에 포함된다고 보고 2칸 확보 |
| ka10171 | 조건검색 목록조회 | websocket | trnm=CNSRLST | 선택(조건식 대안) | 실시간 조건검색 전에 반드시 먼저. **앱의 WebSocket 연결 하나를 함께 쓴다**(LOGIN 한 번, 같은 연결로 CNSRLST·CNSRREQ, 별도 연결 금지) |
| ka10173 | 조건검색 실시간 | websocket | trnm=CNSRREQ, seq, search_type=1, stex_tp=K | 선택(7단계) | 843=I 편입 / D 이탈. 0B·0J와 같은 앱 연결에서 보낸다 |

kt로 시작하는 주문 API는 허용 목록에 없고 client가 차단한다.

DART(OpenAPI)·네이버는 키움이 아니므로 별도로 정리:
- DART: 아래 표. 네이버: 아래 '네이버 뉴스 검색'.

### DART OpenAPI (opendart.fss.or.kr 공식 개발가이드 2026-12-08 확인 + 실제 응답)
공통: `https://opendart.fss.or.kr/api/<이름>`, GET, UTF-8. 입력 `crtfc_key`(인증키 40자, 필수, **URL 쿼리에 들어가므로 가림 필수**). JSON 응답은 `status`·`message`·`list`.

| API | 입력값(우리가 넣을 값) | 응답 필드(쓰는 것) | 쓰는 곳 |
| --- | --- | --- | --- |
| corpCode.xml(고유번호, DS001) | crtfc_key만 | **ZIP 파일**(안에 CORPCODE.xml). `<list>`마다 corp_code(8자리), corp_name, corp_eng_name, stock_code(6자리, 상장사만), modify_date(YYYYMMDD) | corp_map, 7일마다 |
| fnlttMultiAcnt.json(다중회사 주요계정, DS003) | corp_code(쉼표로 **최대 100개**, 넘으면 021), bsns_year(4자리, **2015년 이후**), reprt_code(11013 1분기 / 11012 반기 / 11014 3분기 / 11011 사업) | rcept_no, bsns_year, stock_code, reprt_code, account_nm, fs_div(CFS 연결 / OFS 별도), sj_div(BS / IS), thstrm_nm, thstrm_dt('2025.12.31 현재' / '2025.01.01 ~ 2025.12.31'), thstrm_amount, thstrm_add_amount(누적), frmtrm_amount(전기), bfefrmtrm_amount(전전기, 사업보고서만), ord, currency. **corp_code는 응답에 없어 stock_code로 잇는다.** | financials |
| accnutAdtorNmNdAdtOpinion.json(회계감사인의 명칭 및 감사의견, DS002 apiId 2020009) | corp_code(**1개**), bsns_year, reprt_code=11011 | rcept_no, corp_cls(Y/K/N/E), corp_code, corp_name, bsns_year(**'제57기 \n(당기)'처럼 당기·전기·전전기 구분 문자열**), adtor, adt_opinion, adt_reprt_spcmnt_matter(2019-12-08까지), emphs_matter(강조사항, 2019-12-09부터), core_adt_matter, stlm_dt | audit_opinions |

- **실제 응답(2026-12-08, 삼성전자 2025 사업보고서·2026 3분기, check_dart.py)**: account_nm은 유동자산·비유동자산·자산총계·유동부채·비유동부채·부채총계·**자본금**·이익잉여금·**자본총계**·**매출액**·**영업이익**·법인세차감전 순이익·**당기순이익(손실)**·총포괄손익(CFS·OFS 각 한 벌). 당기순이익은 이름 뒤에 '(손실)'이 붙어 앞부분으로 찾는다. 금액은 '43,601,051,000,000' 같은 쉼표 문자열(원). 감사의견 응답은 당기·전기·전전기가 각각 2줄씩 같은 값으로 왔다(연결·별도 구분 필드는 없음), adt_opinion '적정의견', emphs_matter '해당사항 없음'. **현대차(005380)·대한항공(003490) 2025 사업보고서는 status 000인데 6줄 모두 bsns_year '-', adtor '-', adt_opinion null**로 왔다(DART가 그 보고서의 감사의견 표를 정형화하지 못한 경우로 보임) → '감사의견 없음'(재무 확인 불가, 통과)으로 둔다.
- **상태 코드**: 000 정상, 010 등록되지 않은 키, 011 사용할 수 없는 키, 012 접근할 수 없는 IP, 013 조회된 데이터 없음, 014 파일 없음, 020 요청 제한 초과, 021 회사 수 초과(최대 100건), 100 필드 값 부적절, 101 부적절한 접근, 800 시스템 점검, 900 정의되지 않은 오류, 901 개인정보 보유기간 만료 키. → client: 013은 빈 결과, 020은 바로 멈춤, 010/011/012/901은 인증 오류, 800/900·HTTP 5xx·연결 오류는 2초 쉬고 최대 3번 다시.
- **호출 제한**: 가이드에는 status 020 설명의 "일반적으로는 20,000건 이상의 요청에 대하여 이 에러 메시지가 발생" 한 줄뿐이다(하루 기준인지·분당 제한·다중회사 1회가 몇 건인지는 적혀 있지 않음, FAQ '오픈API 이용한도' 본문은 자동으로 열리지 않아 확인 못 함). 그래서 0.2초 간격(분당 최대 300)으로 부르고, 하루 수를 api_usage에 세어 10,000(절반)에서 멈춘다.

**공시(5단계, 공식 개발가이드 2026-12-10 확인 + 실제 응답)**

| API | 입력값(우리가 넣을 값) | 응답 필드(쓰는 것) | 쓰는 곳 |
| --- | --- | --- | --- |
| list.json(공시검색, DS001) | bgn_de·end_de(YYYYMMDD; corp_code 없으면 3개월 이내), **corp_cls 한 값(Y 유가·K 코스닥)**, page_no, page_count(최대 100). last_reprt_at 기본 N, sort date·sort_mth desc 기본 | status, total_count, total_page, list[corp_cls, corp_name, corp_code, stock_code, report_nm, rcept_no, flr_nm, rcept_dt, rm] | disclosures, 60초·시작·밤 |
| piicDecsn.json(유상증자 결정, DS005) | corp_code, bgn_de·end_de(**최초 접수일 기준** → 정정공시는 365일 전부터 찾고 rcept_no 일치 줄, 없으면 마지막 줄) | ic_mthn(증자방식), nstk_ostk_cnt(신주 보통주), bfic_tisstk_ostk(증자 전 보통주 총수), fdpp_fclt·bsninh·op·dtrp·ocsa·etc(조달 목적별 금액). **증자 금액·발행가 필드는 없다** → 규모 = 신주 / 증자 전 주식수 | detail(method, shares, ratio_pct, fund) |
| cvbdIsDecsn.json(CB) / bdwtIsDecsn.json(BW) | 같음 | bd_fta(권면총액), cv_prc / ex_prc, cvisstk_tisstk_vs / nstk_isstk_tisstk_vs(주식총수 대비 %), bdis_mthn, act_mktprcfl_cvprc_lwtrsprc(리픽싱 최저) | detail(amount, price, shares_pct, method) |
| tsstkAqDecsn.json(자기주식 취득) | 같음 | aqpln_prc_ostk(취득예정 금액), aqpln_stk_ostk(주식수), aq_mth, aqexpd_bgd~edd | detail(amount, shares, method, period) |
| document.xml(공시서류원본, DS001) | rcept_no | **ZIP**(안에 HTML 비슷한 XML, meta는 euc-kr이지만 실제 UTF-8). 공급계약은 DS005 API가 없어 표에서 '1. 판매ㆍ공급계약 내용' 뒤 계약금액(총액), 최근 매출액, 매출액 대비(%), 계약상대, 계약기간 시작·종료일을 글자 라벨로 찾는다(2026-12-10 실제 원문 2건으로 확인, tests/fixtures/dart_contract_doc.xml) | detail(amount, recent_sales, sales_pct, party, start, end) |

- 실측(2026-12-10): **total_count는 항목 수**(가이드는 '총 페이지 수'로 잘못 적음; 유가 286건 3쪽, 코스닥 311건 4쪽). report_nm 끝에 공백과 '(…)' 비고가 붙기도 한다. 숫자는 쉼표 문자열, 없으면 '-'. 자회사 공시('자회사의 주요경영사항')는 DS005 상세가 비어 있다(→ '원문 확인 못 함'). 상세는 그 유형 새 공시일 때만 1회. 뷰어 `https://dart.fss.or.kr/dsaf001/main.do?rcpNo=<rcept_no>`.

### 네이버 뉴스 검색 (5단계, config `news.provider`)
| 공급자 | 주소·헤더 | 확인 |
| --- | --- | --- |
| apihub(기본) | `GET https://naverapihub.apigw.ntruss.com/search/v1/news`, X-NCP-APIGW-API-KEY-ID·X-NCP-APIGW-API-KEY | ncloud 공식 문서(2026-11-24판) 확인 + 실제 응답(2026-12-10 check_naver.py: 삼성전자 20건 중 제목에 종목명 4건) |
| developers | `GET https://openapi.naver.com/v1/search/news.json`, X-Naver-Client-Id·X-Naver-Client-Secret | **미확인**(문서를 자동으로 읽지 못함). 쓰려면 check_naver.py로 확인 |

- 입력 query(종목명), display 1~100(우리 20), start 1~1000, sort date. 응답 items[title(<b> 강조), originallink, link, description, pubDate 'Thu, 10 Dec 2026 19:16:00 +0900']. 오류 400 SE01~SE06·404 SE05·500 SE99, 게이트웨이 401·403(인증 → 그날 멈춤)·429(한도 → 그날 멈춤). 검색 API 하루 25,000회.
- 키 .env `NAVER_CLIENT_ID`·`NAVER_CLIENT_SECRET`(두 공급자 같은 이름). title의 태그를 떼고 엔티티를 풀고, 제목에 종목명이 든 기사만 title·link·pub_at 저장(description 버림, 요약 없음).

## 5. 호출 수 계산

가정: 후보 풀 400종목 중 98종목은 WebSocket, 나머지 302종목은 ka10095 100개씩 묶음 조회(7장 1번에서 최대 100개 확인). ka10032는 30위가 한 쪽에 들어온다고 보고, ETF 등 제외로 모자라면 1쪽 더(최대 2배).

묶음이 10개 미만일 때를 위한 대안(풀 150, 2분 주기, 밤 일봉 ka10081 개별 조회)은 확인 결과 필요 없다. `nightly.daily_source`만 예비로 남긴다.

### 키움 REST, 장중 1분 기준
| 항목 | 계산 | 1분당 |
| --- | --- | --- |
| ka10032 거래대금상위 | 30초마다 1~2쪽 | 2~4 |
| ka10095 풀 조회 | 30초마다 ⌈302/100⌉=4 | 8 |
| ka10095 테마 구성 합집합(theme_wide, 2026-12-10) | 30초마다 ⌈673/100⌉=7 | 14 |
| ka10051 투자자 순매수 | 5분마다 2시장 | 0.4 |
| ka90005 프로그램 | 5분마다 2시장 | 0.4 |
| ka10065 수급 상위 | 하루 4회 × 2(외국인·기관) | 평소 0, 해당 분 8 |
| 합계 | | **평소 약 11, 가장 많은 분 약 21** |

- **호출 한도 자동 조절(2026-12-10, kiwoom/client.py)**: 429·1700~1702가 `kiwoom.adaptive_window_sec` 60초 안에 `adaptive_hits` 2번 이상이면 간격 ×`adaptive_factor` 1.5(최대 `adaptive_max_sec` 1.0초), 한도 오류 없이 `adaptive_recover_calls` 100번 부르면 `adaptive_recover_step` 0.05초씩 되돌린다(0.25초 아래로는 안 감). 2초 쉬고 3번 다시 시도는 그대로. job daily 끝에 '한도 오류 N번 · 간격 최대 X초'. 실측: 12/9 밤 2,633회 중 62번, 12/10 밤 2,655회 중 74번 429(12/8 밤은 job daily가 아침에 돌아 0). 같은 시각 다른 키움 호출 프로세스는 없었다(키움 MCP 서버만 떠 있고 호출 없음).
- 우리 간격 규칙(0.25초)의 상한은 1분 240회이므로 평소 약 5%, 가장 많을 때 약 9%만 쓴다. 키움 명세에는 초당 호출 제한 숫자가 없어 이 규칙을 상한으로 보고, 429나 1700~1702가 나오면 재시도 후 30초 주기를 60초로 늘린다.
- 하루 장중 합계: 11 × 390분 ≈ 4,300회.
- WebSocket: 종목 98 + 지수 2 = 100(한도 안). REST 호출 수에는 들어가지 않는다.
- 장 전: ka10099 2~6쪽 + ka90001 1~3쪽 + ka90002 테마 수(약 200~300, check_themes.py로 확인) ≈ 310회, 0.25초 간격이면 약 80초.
- 밤: 전 종목 약 2,600 ÷ 100 = 26회(ka10095) + 수정주가 재수집 수십 회 ≈ 80회, 1분 안팎. 월초엔 월봉 2,600회가 더해져 약 11분.
- 최초 설치: 약 2,570종목 × 4회(일봉 2쪽 + 월봉 1~3쪽) ≈ 10,300회, 약 40분(2026-12-06 10종목 시험 기준 종목당 0.9초).

### DART (키당 하루 약 20,000건)
| 항목 | 하루 |
| --- | --- |
| list.json 60초 × 유가·코스닥 2 (앱이 켜진 08:10~16:00 약 470분) | 약 950 (+ 새 건수가 한 쪽 넘는 경우 다음 쪽) |
| 앱 시작(직전 거래일~오늘 전체) + 밤 `job disclosures`(그날 전체) | 약 15 + 약 7 |
| 상세(유상증자·CB·BW·자기주식 취득·공급계약 원문, 그 유형 새 공시만) | 약 60 (12/10 실측 57) |
| 재무 주 1회(fnlttMultiAcnt 100개씩 × 9종: 사업보고서 올해·작년·재작년 + 3분기·반기·1분기 올해·작년) + corpCode 1 | 약 235 (해당 날만) |
| 감사의견(회사 1개씩. 처음엔 전체 약 2,500, 그 뒤엔 최근 사업보고서 rcept_no가 바뀐 종목만) | 평소 0~수십, 3~4월 주간 실행에 최대 약 2,500 |
| 합계 | **평소 약 1,050, 가장 많은 날 약 3,700 → 멈춤선 10,000 안** |

### 네이버 뉴스 (하루 25,000회)
| 항목 | 하루 |
| --- | --- |
| 주도센터 종목: 5분마다 최대 60종목 × 94회(08:10~16:00) | 최대 5,640 (보통 대장·주도 구성 20~40종목이라 약 3,000) |
| 클릭 시 검색(종목별 5분 캐시) | 약 500 |
| 합계 | **최대 약 6,100 → 한도의 25%** |

- 안전장치: api_usage('naver')가 `news.stop_at` 23,000을 넘으면 그날 뉴스 검색을 멈춘다(재료 판정은 기본 DART 공시만).

## 6. config.yaml 주요 항목(기본값)

```yaml
exchange: KRX        # 확정(0장 주의 참고). SOR(통합)은 쓰지 않는다
kiwoom: {min_interval_sec: 0.25, retry_sleep_sec: 2, retry_max: 3, ws_max: 100, ws_reserved_index: 2, watch_batch: 100}
nightly: {daily_source: watch}   # watch(ka10095 100개 묶음). daily_chart(ka10081 개별)는 예비
schedule: {premarket: "08:30", open: "09:00", close: "15:30", close_save: "15:40", nightly: "20:30",
           rank_poll_sec: 30, pool_poll_sec: 30, dart_poll_sec: 60, news_poll_min: 5, flows_poll_min: 5, snapshot_min: 10,
           supply_slots: ["09:50", "11:00", "13:00", "15:20"], watch_window: ["09:00", "09:30"], supply_alert: "09:50"}
leader: {rank_top: 30, rank_max_pages: 3, min_chg: 4.0, leading_chg: 5.0, leading_cnt: 3, min_card_members: 1,
         kki_value_krw: 100000000000, kki_chg: 29.0, kki_days: 250, theme_source: my_first, sector_cards: true, sector_can_lead: false, gap_min_chg: 2.0, gap_watch_min: 60, alert_cooldown_sec: 60,
         limit_up_chg: 29.5, rank_min_sum_krw: 10000000000,
         rule: theme_wide, lead_min_n: 4, lead_r: 3.0, lead_b: 0.6, lead_s5: 2, lead_v_krw: 100000000000,
         theme_weight_cap: 0.25, leader_min_value_krw: 10000000000, card_sort: value, max_cards: 12, merge_overlap: true,
         avg_value_days: 20}   # 2026-12-10 6-2단계. rule: top30이면 옛 규칙
backfill: {bar_complete_after: "20:10", aftermarket_start: "2026-09-14"}
market: {holidays: ["2026-12-25", "2026-12-31", "2027-01-01"]}   # 비어 있으면 휴장일도 평일이면 장중으로 판단
ui: {always_on_top: true, alerts: true, sound: true, show_three_beat_badge: false}   # 3박자 배지는 7단계 전까지 숨김
# kiwoom에 추가: auth_error_codes: [8005, 8031, 8103], ws_ping_timeout_sec: 90, ws_backoff_max_sec: 30
# schedule에 추가: premarket_open "08:00", rank_start "09:01", watch_until "09:30", close_grace_sec 60, closed_poll_min 5, ui_batch_ms 200
three_beat: {m2_days: 490, near_ratio: 0.95, min_history_days: 490, recent_break_days: 10, gc_short: 5, gc_long: 20, gc_within: 3, vol_mult: 2.0, vol_avg_days: 20, value_min_krw: 10000000000, list_threshold: 20}
pool: {max: 400, m2_ratio: 0.85, gc_gap: 1.10, recent_theme_days: 5}
news: {provider: apihub, min_interval_sec: 0.2, retry_sleep_sec: 2, retry_max: 3, timeout_sec: 10, poll_min: 5, cache_min: 5,
       max_targets: 60, display: 20, stop_at: 23000, keep_days: 21}
dart: {base_url: "https://opendart.fss.or.kr/api", min_interval_sec: 0.2, retry_sleep_sec: 2, retry_max: 3, timeout_sec: 20,
       daily_limit: 20000, stop_ratio: 0.5, corp_code_refresh_days: 7, multi_batch: 100}   # 하루 10,000회에서 멈춤
finance: {capital_impair_min_ratio: 0.0}   # 잠식률이 이 값보다 크면 탈락(0.0 = 조금이라도 잠식이면, 0.5로 바꿀 수 있음)
backfill에 추가: new_listing_max 50, adj_redo_max 20   # job daily가 한 번에 백필하는 새 종목·수정주가 바뀐 종목 수
material: {poll_sec: 60, corp_cls: [Y, K], max_pages_live: 5, max_pages_all: 30, use_news: false,
           rules: [{name, cat: good|hold|bad|none, any: [...], not: [...], status, periodic, detail: piic|cb|bw|tsstk|contract}, ...]}
alert: {enabled: true, hours: ["08:00", "16:00"], contract_sales_pct: 10, dilution_mcap_pct: 10, mute_shortcut: "Ctrl+Shift+M",
        visible_per_theme: 5,
        sounds: {good: {mac: Glass, win: SystemAsterisk}, hold: {mac: Pop, win: SystemDefault},
                 bad: {mac: Basso, win: SystemHand}, status: {mac: Sosumi, win: SystemExclamation}}}
comment: {templates: {contract, piic, cb, bw, tsstk, theme, state, past, past_none}, past_min_n: 5, size_edges: [10, 30],
          banned_words: [매수, 매도, 사라, 팔아, ...]}   # 틀에 금지어가 있으면 config 오류
```

## 7. 실제 응답으로 확인할 것 (scripts/check_*.py)

완료한 항목에는 결과와 날짜를 적는다.

1. ~~ka10095에 `|`로 한 번에 넣을 수 있는 종목 수~~ **완료(2026-12-06, check_watch.py)**: 최대 100개. 101개부터 return_code 5 "허용된 요청 개수를 초과[1634]". `kiwoom.watch_batch: 100`.
2. ~~20:30 ka10095 일봉에 애프터마켓 체결이 섞이는지~~ **완료(2026-12-06, check_aftermarket.py)**: 2026-12-04 거래대금 상위 5종목의 시·고·저·종·거래량·거래대금이 ka10095와 ka10081에서 KRX·통합 모두 같음(30개 값 전부). 밤 일봉은 ka10095로 받는다. 단, 확인은 주말(장 마감 후 최종값)에 했고 20:30 당일에 다시 본 것은 아니다. 통합 값에는 NXT 체결이 섞인다(0장 주의).
3. ~~거래소 구분 기본값~~ **완료(2026-12-06)**: KRX로 정함. 이유는 0장 주의.
4. ka10032 한 쪽에 몇 줄이 오는지: **100줄(2026-12-06)**. 보통 1쪽으로 보통주 30개가 차고, 못 채우면 3쪽까지 받는다. **ETF는 섞인다(2026-12-06 확인: KODEX 200, KODEX 인버스, KODEX 레버리지가 상위 5위 안)** → stocks.kind로 걸러 30위를 채운다.
   **거르는 기준 완료(2026-12-06, ka10099 실제 응답, logic/universe.py)**:
   - marketCode '0'(거래소)·'10'(코스닥)만 주식. 코스피 목록에 섞여 오는 ETF '8', ETN '60'·'70'·'90', 리츠 '6', 인프라 '2', 뮤추얼펀드 '4'는 제외.
   - 우선주: 종목코드 끝자리가 '0'이 아님(코스피 107, 코스닥 2). 이름 끝 '우'와 정확히 일치. 이름으로 거르면 '에코글로우'·'성우'가 잘못 걸려서 코드로 거른다.
   - 스팩: companyClassName '스팩' 또는 이름 규칙(스팩N호·제N호스팩·기업인수목적). 분류값만으로는 '유진스팩10호' 등 4개가 빠지고, '아인스팩씨엔에스'(일반 기업)는 남겨야 해서 둘 다 쓴다.
   - 결과: 보통주 2,570 / 우선주 109 / 스팩 68 / ETF 1,194 / ETN 360 / 리츠 22 / 인프라 2 / 펀드 1.
5. ~~키움 테마 개수(ka90001)와 ka90002 date_tp 없이 호출되는지~~ **완료(2026-12-06, job themes·check_themes.py)**: 테마 142개(ka90001 2쪽: 100+42), ka90002는 date_tp 없이 테마마다 1쪽, 구성종목 897건(639종목), 145회 36초. **커버리지가 좁다**: 12/4 거래대금 상위 보통주 30개 중 16개(엑스게이트·지니언스·SK스퀘어·HD현대일렉트릭 등)가 어느 키움 테마에도 없다. 삼성전자도 '반도체_생산' 1개뿐. → 내 테마 사전이 꼭 필요하다.
   **추가 확인(2026-12-06)**: ka90001은 date_tp(1·5·10·30·99)·flu_pl_amt_tp(1~4) 20가지 조합 모두 142개(2쪽)로 같고 합집합도 캐시와 같다. 종목검색(qry_tp=2)도 캐시와 같다(삼성전자 1개, SK하이닉스 1개, 엑스게이트·지니언스·HD현대일렉트릭 0개). **캐시를 덜 받은 게 아니라 키움 REST 테마 자체가 적다** → 업종 카드와 CSV 사전 추가.
6. 0J 지수 구독이 100개 한도에 들어가는지, 101개째 등록 시 오류 응답.
7. ~~ka10001 재무 필드가 실제로 어떤 값으로 오는지~~ **완료(2026-12-06, check_stock_info.py)**: 필드 이름은 명세 표와 맞음. 현재가·고저가·상하한가·거래량·시가총액(억원)·자본금(억원)이 ka10095와 같음. 매출·영업이익·순이익은 억원, 최근 한 해치. 상장주식(flo_stk)·유통주식(dstr_stk)·ka10095 주식수(stkcnt)는 천주 단위(명세와 다름, 주식수×현재가 = 시가총액으로 확인).
8. ka10051 종합 행의 업종코드 형식: **KRX면 `001`·`101`(2026-12-06)**. 장중 갱신 주기는 아직 확인 안 함(월요일 장중).
9. 네이버 약관에서 뉴스 건수를 재료 판정에 써도 되는지: 사람이 원문 확인 후 `material.use_news`를 true로 바꿀지 결정(기본 false, 그때까지 재료 판정은 DART 공시만, 뉴스는 화면 표시만).
15. **공시 분류·쪽 넘김(2026-12-10, check_disclosures.py)**: 12/10 유가 286·코스닥 311건. 호재 38(공급계약 30·소각 3·자기주식 취득 3·신탁 2), 보류 56, 악재 24, 없음 479. list.json은 rcept_no 순이 아님(4장). 분류는 링크를 열어 사람이 확인. 공급계약 원문 표 파서는 실제 2건(인바이오 등)으로 확인. 앱 실제 실행(19:19): 시작 수집 437건(알림 없음), 우리 종목 alerts 106건 중 중요 34건, 뉴스 78건 저장, 오류 없음.
16. **네이버 apihub(2026-12-10, check_naver.py)**: 키 정상, 삼성전자 20건 중 제목에 종목명 4건(나머지는 본문에만 있는 기사). developers 공급자는 미확인.

10. 같은 앱키의 토큰·WebSocket 중복 동작 **완료(2026-12-06, check_token_session.py)**: 0장 '같은 앱키' 항목.
11. 0B·0J 실시간 수신(필드 값·단위, 끊김 복구)은 장중에만 확인된다. 월요일 장중 확인 항목.
12. **일봉 종가와 애프터마켓(2026-12-06 조사, DB는 아직 그대로)**: KRX 애프터마켓(16:00~20:00)이 2026-09-14에 시작된 뒤로 ka10081·ka10086 일봉 종가(고가·저가·거래량도)는 20시 마지막 체결까지 포함한 값이다. ka10081·ka10086에 정규장만 고르는 입력은 없고(명세), 두 TR 값은 같다. 정규장 종가는 다음 거래일의 기준가(= 현재가 − pred_pre, ka10095 base_pric)로만 얻을 수 있다. 대형주 10종목은 9/14 봉부터 10개 모두 어긋난다(그 전에는 207940·068270의 수정주가 반올림 차이만). 영향과 고치는 방법은 사용자 결정 대기.
    **적용(2026-12-07, `job regular-close`, 2,584회 13.0분)**: 9/14 이후 next_day 141,617봉(그중 값이 실제로 바뀐 봉 116,153), 저가~고가 밖이라 안 고친 봉 160개(35종목, data/regular_close_issues.csv; 9월 91·10월 66·11월 3, 엘앤씨바이오 13·코나아이 10·알파칩스 10 등 거래정지·기준가 조정이 있던 종목). 수정주가 불일치로 건너뛴 종목 2개(206560·317240, 12/2~12/4 가격이 같음). 12/4 봉은 실행 중 키움이 12/7 자리 봉(거래량 0, 종가 = 기준가)을 만든 1,246종목은 next_day(= 기준가)로, 나머지 1,324종목은 ext로 남아 12/7 08:40 `job base-close`가 채운다. 지표 다시 계산.
    **2026-12-07 아침 `job base-close`**: 08:25에도 오늘 기준가가 나와 있었다(ka10095 dt = 12/7).
    **덱스터(206560)·TS트릴리온(317240), 2026-12-07 확인**: 둘 다 주식병합(덱스터 2:1, TS트릴리온 5:1)으로 매매거래정지(11/17~12/4, 11/12~12/4) 뒤 12/7 재개. ka10001 상장주식 25,411,736→12,706,000주(액면 1,000원), 29,176,711→5,835,000주(액면 2,500원). 기준가 1,602 = 801×2, 3,985 = 797×5. `job backfill --codes 206560,317240 --redo --no-list`로 일봉·월봉을 수정주가로 다시 받고 지표를 다시 계산(12/4 종가 1,602·3,985, next_day).
    **수정주가와 pred_pre(2026-12-08 실측)**: ka10081 upd_stkpc_tp=1의 종가·고가·저가는 수정되지만 pred_pre(전일대비)는 수정 전 값이다(케이아이이 9/28 수정 10,875·원래 21,750, 전일대비는 둘 다 −400; 유니슨은 병합으로 5배). 그래서 수정 이벤트(증자·분할·병합) 전 날짜는 '다음 날 현재가 − pred_pre'가 틀린다. 고친 식(`logic/regular_close.next_day_estimate`): d일 정규장 종가 = (d+1 수정 전 종가 − pred_pre) × (d+1 수정 종가 / d+1 수정 전 종가). 비율이 정수가 아니면(유상증자 등) 1원 안팎 반올림 차이. 백필·regular-close는 수정 전 1쪽(upd_stkpc_tp=0)도 받아 이 식을 쓴다(종목당 1회 추가). job daily는 '어제' 봉만 고쳐 영향이 없어 그대로.
    **적용(2026-12-08, `job adj-close --apply`, 2,647회 11.1분)**: 9/14 이후 수정 이벤트 종목 76개 중 39종목 617봉을 바꿈(범위 밖이던 ext→next_day 179, 범위 안이었지만 값이 틀린 next_day 438: 차이 중앙 0.78%·최대 15.3%·1% 이상 178봉). 새 식으로도 범위 밖 0, 바뀐 39종목 지표 다시 계산. 목록은 data/adj_close_report.csv. 조사만 할 때는 `job adj-close`(DB 그대로), 반영은 `--apply`.
    **남은 범위 밖 1건: 진코스텍(250030) 2026-10-14**: 10/15 코넥스→코스닥 이전상장(stocks.listed_dt 2026-10-15, 10/14 이전 평균 거래량 약 3,600주). 10/15 기준가 23,850은 코스닥 상장 기준가(평가가격)라 10/14 코넥스 종가(27,950)와 이어지지 않는다. 그 봉은 ext(원래 종가)로 둔다. 참고: 이 종목처럼 이전상장 종목은 이전 전 코넥스 봉이 일봉에 섞여 있어 M2(2년 고가) 등이 코넥스 가격을 포함한다.
13. **인포스탁 테마 TR(2026-12-07 kiwoom-spec 확인)**: 없다('인포스탁' 검색 결과 없음). 테마 TR은 ka90001·ka90002뿐. 내 테마는 사용자가 영웅문 [0654]·네이버를 보고 직접 CSV로 넣는다.
14. **끼 기준(2026-12-07 사용자 결정)**: 거래대금 1,000억 이상 + 종가 +29% 이상(`leader.kki_chg: 29.0`). 정규장 종가로 다시 센 표(2026-12-04까지 250거래일, 보통주 2,570):

    | 거래대금 \ 등락률 | +10% | +15% | +20% | +29% |
    | --- | --- | --- | --- | --- |
    | 1,000억 (전체 %) | 21.5 | 17.8 | 14.0 | 7.7 |
    | 2,000억 (전체 %) | 11.9 | 9.9 | 7.7 | 3.8 |
    | 3,000억 (전체 %) | 7.8 | 6.5 | 5.1 | 2.5 |
    | 1,000억 (12/4 상위 30) | 30 | 27 | 23 | 15 |
    | 2,000억 (12/4 상위 30) | 29 | 26 | 21 | 13 |
    | 3,000억 (12/4 상위 30) | 27 | 23 | 18 | 11 |

15. **주도 테마 theme_wide 비교(2026-12-10, check_leading.py, DB 일봉)**: 일봉 거래대금은 애프터마켓 포함, 상한가는 등락률 ≥ 29.5, 거래정지는 오늘 종목 목록 기준.
    | 날짜 | 옛 규칙(top30) 주도 | theme_wide 주도(같이 움직인 테마) |
    | --- | --- | --- |
    | 12/8 | 2차전지 | AI·클라우드, 로봇, 그린카_하이브리드카/전기차(2차전지_완제품, 합성고무), 2차전지_소재, 합성수지, 스마트 그리드(휴대폰_수동부품) |
    | 12/9 | 없음 | 그린카_하이브리드카/전기차(**자동차_전장화 수혜** — 그 자체도 기준 충족: n 10 · 2,894억 · 2.8배 · R +4.1% · 상승 90%, 자동차_차량용 반도체; 대장 현대모비스 같음), **휴대폰_케이스/기구물**(n 7 · 1,351억 · 4.0배 · R +4.4% · 상승 71%; 태블릿 PC) |
    | 12/10 | 보안 | 보안, PCB(LED, 휴대폰_카메라, 스마트폰_애플 관련주), 전자결제, 반도체_시스템반도체(코스닥_라이징스타, 코스닥_히든챔피언), SI |
    - 사용자가 12/9에 짚은 두 테마가 모두 잡힘. 장중 실제 확인(ka10095 7회 응답 시간, 장중 카드 값)은 다음 장중에 앱으로.
