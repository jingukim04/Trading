-- 황금키형 매매 도우미 SQLite 스키마 (docs/design.md 2장)
-- 날짜 'YYYY-MM-DD', 시각 KST ISO 문자열, 금액 원 단위 INTEGER, 등락률 % REAL.
-- 이번 단계(3단계): stocks, daily_bars, monthly_bars, high_ladder, chart_stats, backfill_progress, job_runs

CREATE TABLE IF NOT EXISTS stocks (
    code          TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    market        TEXT NOT NULL,              -- KOSPI / KOSDAQ / OTHER
    market_code   TEXT NOT NULL,              -- ka10099 marketCode
    kind          TEXT NOT NULL,              -- common / preferred / spac / etf / etn / reit / infra / fund / other
    listed_dt     TEXT,
    list_count    INTEGER,
    state         TEXT,
    audit_info    TEXT,
    order_warning TEXT,
    up_name       TEXT,
    company_class TEXT,
    is_managed    INTEGER NOT NULL DEFAULT 0, -- state 또는 auditInfo에 '관리종목'
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stocks_kind ON stocks(kind, market);

-- 일봉: 수정주가, 3년치. value_krw는 원(ka10081 백만원 × 1,000,000)
CREATE TABLE IF NOT EXISTS daily_bars (
    code      TEXT NOT NULL,
    dt        TEXT NOT NULL,
    open      INTEGER,
    high      INTEGER,
    low       INTEGER,
    close     INTEGER,
    volume    INTEGER,
    value_krw INTEGER,
    adj_flag  INTEGER NOT NULL DEFAULT 1,     -- 1 수정주가
    close_ext INTEGER,                         -- ka10081 원래 종가(2026-09-14부터 애프터마켓 포함). close는 판정용 정규장 종가
    close_src TEXT,                            -- regular(9/14 전) / next_day(다음 날 현재가−전일대비) / base(ka10095 기준가) / ext(아직 못 고침)
    PRIMARY KEY (code, dt)
) WITHOUT ROWID;

-- 월봉: 수정주가, 상장 이후 전부. dt는 그 달 첫 거래일. value_krw는 원(ka10083 명세 단위 원)
CREATE TABLE IF NOT EXISTS monthly_bars (
    code      TEXT NOT NULL,
    dt        TEXT NOT NULL,
    open      INTEGER,
    high      INTEGER,
    low       INTEGER,
    close     INTEGER,
    volume    INTEGER,
    value_krw INTEGER,
    PRIMARY KEY (code, dt)
) WITHOUT ROWID;

-- 고가 계단: 최근부터 과거로 누적 최고가를 넘는 봉만. 현재가 이상인 첫 계단 = N년 신고가 기준일
CREATE TABLE IF NOT EXISTS high_ladder (
    code        TEXT NOT NULL,
    level_price INTEGER NOT NULL,
    last_dt     TEXT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('D', 'M')),  -- D 일봉, M 월봉
    PRIMARY KEY (code, level_price)
) WITHOUT ROWID;

-- 밤에 미리 계산해 두는 차트 지표(다음 거래일 장중에 읽기만 함)
CREATE TABLE IF NOT EXISTS chart_stats (
    code            TEXT PRIMARY KEY,
    calc_dt         TEXT NOT NULL,            -- 계산에 쓴 마지막 일봉 날짜
    prev_close      INTEGER,
    m2              INTEGER,                  -- 직전 490거래일 고가 최고값
    m2_dt           TEXT,
    m2_days         INTEGER,                  -- 실제 본 거래일 수(상장 2년 미만이면 490보다 적음)
    near_price      REAL,                     -- m2 × near_ratio
    ath             INTEGER,                  -- 상장 이후 최고가(가진 일봉·월봉 안)
    ath_dt          TEXT,
    gc_sum_short    INTEGER,                  -- 직전 (단기-1)일 종가 합 (5일선이면 4일)
    gc_sum_long     INTEGER,                  -- 직전 (장기-1)일 종가 합 (20일선이면 19일)
    gc_price        REAL,                     -- 오늘 단기선 > 장기선이 되는 현재가 경계
    gc_prev_below   INTEGER,                  -- 어제 단기선 ≤ 장기선
    gc_recent_dt    TEXT,                     -- 어제·그제 교차일
    vol_avg20       REAL,
    hist_days       INTEGER,                  -- 완성된 일봉 수(min_history_days 미만이면 차트① 탈락)
    brk_dt          TEXT,                     -- 최근 돌파 기간 안 첫 돌파일(종가 > 그날 기준 직전 490거래일 고가)
    brk_close       INTEGER,                  -- 그날 종가
    brk_peak        INTEGER,                  -- 그 돌파의 옛 고점
    brk_peak_dt     TEXT,
    brk_hold_price  REAL,                     -- 유지선 = brk_peak × near_ratio
    brk_n_years     INTEGER,                  -- 돌파 당시 등급(기간 안 최고). 역사적이면 NULL
    brk_is_ath      INTEGER,
    brk_last_dt     TEXT,                     -- 기간 안 마지막 돌파일
    brk_count       INTEGER,                  -- 기간 안 돌파 횟수
    kki             INTEGER,                  -- 다음 단계(주도센터)에서 채움
    kki_dt          TEXT,
    updated_at      TEXT NOT NULL
);

-- 백필 진행 기록: 종목별로 끝난 것만 남겨 중간에 멈춰도 이어서 받는다
CREATE TABLE IF NOT EXISTS backfill_progress (
    code            TEXT PRIMARY KEY,
    daily_rows      INTEGER,
    monthly_rows    INTEGER,
    first_daily_dt  TEXT,
    first_monthly_dt TEXT,
    done_at         TEXT,                     -- NULL이면 아직 안 끝남
    error           TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job         TEXT NOT NULL,
    trade_dt    TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,                -- running / ok / failed / stopped
    message     TEXT
);

-- 키움 테마 캐시(장 전에 한 번 받고 장중에는 다시 부르지 않는다. ka90001 → ka90002)
CREATE TABLE IF NOT EXISTS themes (
    theme_cd     TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    stock_cnt    INTEGER,
    updated_dt   TEXT NOT NULL               -- 받은 날(KST)
);

CREATE TABLE IF NOT EXISTS theme_members (
    theme_cd     TEXT NOT NULL,
    code         TEXT NOT NULL,
    name         TEXT,
    updated_dt   TEXT NOT NULL,
    PRIMARY KEY (theme_cd, code)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_theme_members_code ON theme_members(code);

-- 내 테마 사전: 키움 테마보다 먼저 적용. assign = 이 테마로 묶음, exclude = 이 키움 테마에서 뺌
CREATE TABLE IF NOT EXISTS my_theme_dict (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT NOT NULL,
    theme_name   TEXT NOT NULL,
    action       TEXT NOT NULL CHECK (action IN ('assign', 'exclude')),
    memo         TEXT,
    updated_at   TEXT NOT NULL,
    UNIQUE (code, theme_name, action)
);

-- 키움 테마 → 내 테마 연결 / 숨김 (2026-12-07). 키움 테마명으로 잇는다(142개 이름이 모두 다름)
CREATE TABLE IF NOT EXISTS theme_links (
    kiwoom_name  TEXT PRIMARY KEY,
    action       TEXT NOT NULL CHECK (action IN ('link', 'hide')),
    my_theme     TEXT,
    memo         TEXT,
    updated_at   TEXT NOT NULL
);

-- 분류 필요: 그날 거래대금 상위 30 중 내 테마(직접·연결)가 없었던 종목
CREATE TABLE IF NOT EXISTS classify_needed (
    dt          TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT,
    first_seen  TEXT NOT NULL,
    best_rank   INTEGER,
    max_chg     REAL,
    value_krw   INTEGER,
    hint        TEXT,                       -- 키움 테마나 업종
    PRIMARY KEY (dt, code)
) WITHOUT ROWID;

-- 장 마감 스냅샷(2026-12-07): 15:30 정규장 마지막 값. 15:30 뒤 ka10032 등락률은 애프터마켓 가격이라
-- 장 마감 모드 화면은 이 값을 쓴다. src: live(앱이 15:30에 켜져 실시간으로 받음) / minute(뒤에 켜서 ka10080 15:30 봉)
CREATE TABLE IF NOT EXISTS close_snapshots (
    dt           TEXT PRIMARY KEY,
    saved_at     TEXT NOT NULL,
    src          TEXT NOT NULL CHECK (src IN ('live', 'minute')),
    quotes_json  TEXT NOT NULL,             -- [{rank, code, name, price, change_rate, value_krw, open, base_price}]
    indices_json TEXT NOT NULL,             -- [{code, name, value, change_rate}]
    flows_json   TEXT NOT NULL              -- [{market, foreign_krw, inst_krw, indiv_krw}]
);

-- 장 마감 테마 구성 시세(6-2단계): 15:30에 앱이 실시간·ka10095로 받은 테마 구성 합집합 정규장 마지막 값.
-- 장 마감 모드에서 theme_wide 주도 판정에 쓴다(없으면 일봉 DB)
CREATE TABLE IF NOT EXISTS close_theme_quotes (
    dt           TEXT NOT NULL,
    code         TEXT NOT NULL,
    name         TEXT,
    price        INTEGER,
    change_rate  REAL,
    value_krw    INTEGER,
    open         INTEGER,
    base_price   INTEGER,
    upper_limit  INTEGER,
    PRIMARY KEY (dt, code)
) WITHOUT ROWID;

-- ===== 4단계: DART 재무 필터 (docs/design.md 2.3) =====
-- 종목코드 ↔ DART 고유번호. corpCode.xml(data/dart/, 주 1회)에서 stock_code 있는 것만
CREATE TABLE IF NOT EXISTS corp_map (
    code        TEXT PRIMARY KEY,
    corp_code   TEXT NOT NULL,
    corp_name   TEXT,
    modify_date TEXT,
    updated_at  TEXT NOT NULL
);

-- 다중회사 주요계정(fnlttMultiAcnt) 보고서 1건 = 1줄. 금액 원. 계정마다 연결(CFS) 우선, 없으면 별도(OFS)
CREATE TABLE IF NOT EXISTS financials (
    code           TEXT NOT NULL,
    bsns_year      TEXT NOT NULL,
    reprt_code     TEXT NOT NULL,              -- 11011 사업 / 11014 3분기 / 11012 반기 / 11013 1분기
    period_end     TEXT,                        -- 당기 기말일(thstrm_dt에서) YYYY-MM-DD
    rcept_no       TEXT,
    fs_div_op      TEXT,                        -- 영업이익을 가져온 재무제표 CFS/OFS
    fs_div_bs      TEXT,                        -- 자본총계·자본금을 가져온 재무제표 CFS/OFS
    revenue        INTEGER,
    op_income      INTEGER,
    op_income_prev INTEGER,                     -- 전기(frmtrm) 영업이익(사업보고서만 판정에 씀)
    net_income     INTEGER,
    total_equity   INTEGER,
    capital_stock  INTEGER,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (code, bsns_year, reprt_code)
);

-- 감사의견: 사업보고서의 당기 행(여러 줄이면 하나라도 비적정이면 비적정)
CREATE TABLE IF NOT EXISTS audit_opinions (
    code           TEXT NOT NULL,
    bsns_year      TEXT NOT NULL,
    rcept_no       TEXT,
    opinion_raw    TEXT,                        -- 당기 행 원문(여러 줄이면 ' / '로)
    opinion        TEXT,                        -- 적정 / 한정 / 부적정 / 의견거절 / NULL(확인 불가)
    going_concern  INTEGER NOT NULL DEFAULT 0,  -- 강조사항에 '계속기업'(경고만)
    auditor        TEXT,
    fetched_at     TEXT NOT NULL,
    PRIMARY KEY (code, bsns_year)
);

-- 재무 판정 결과. trade_dt = 적용 거래일. reasons = JSON(근거 숫자 포함)
CREATE TABLE IF NOT EXISTS finance_screen (
    trade_dt TEXT NOT NULL,
    code     TEXT NOT NULL,
    passed   INTEGER NOT NULL,
    status   TEXT NOT NULL,                     -- pass / fail / unknown(재무 확인 불가, 통과)
    reasons  TEXT NOT NULL,
    PRIMARY KEY (trade_dt, code)
);

-- 외부 API 하루 호출 수(KST 날짜)
CREATE TABLE IF NOT EXISTS api_usage (
    day    TEXT NOT NULL,
    source TEXT NOT NULL,                       -- kiwoom / dart / naver
    count  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, source)
);

-- ===== 5단계: 재료(DART 공시·네이버 뉴스) (docs/design.md 2.4) =====
-- 공시: 유가·코스닥 전부(universe 밖 포함, 쪽 넘김의 '이미 본 건수'를 맞추려고). 화면·판정은 universe로 거른다. 계속 보관
CREATE TABLE IF NOT EXISTS disclosures (
    rcept_no      TEXT PRIMARY KEY,
    corp_code     TEXT,
    code          TEXT,                         -- stock_code(6자리), 없으면 ''
    corp_name     TEXT,
    corp_cls      TEXT,                         -- Y 유가 / K 코스닥
    report_nm     TEXT NOT NULL,                -- 응답 그대로(앞 [기재정정] 등 포함)
    rcept_dt      TEXT NOT NULL,                -- 접수일 YYYY-MM-DD
    flr_nm        TEXT,
    rm            TEXT,
    first_seen_at TEXT NOT NULL,                -- 처음 본 시각(응답에 접수 시각이 없음)
    seen_src      TEXT NOT NULL,                -- live(60초 조회) / startup(앱 시작) / night(밤 작업) / manual(--date)
    category      TEXT NOT NULL DEFAULT 'none', -- good / bad / hold / none
    rule          TEXT,                         -- 맞은 규칙 이름
    correction    INTEGER NOT NULL DEFAULT 0,   -- [기재정정]·[첨부정정]
    status        INTEGER NOT NULL DEFAULT 0,   -- 상태 공시(매매거래정지·관리종목 등)
    periodic      INTEGER NOT NULL DEFAULT 0,   -- 정기공시
    detail        TEXT                          -- 숫자(JSON): 유상증자 방식·CB 권면총액·공급계약 금액 등
);
CREATE INDEX IF NOT EXISTS idx_disclosures_day ON disclosures(rcept_dt, corp_cls);
CREATE INDEX IF NOT EXISTS idx_disclosures_code ON disclosures(code, rcept_dt);
CREATE INDEX IF NOT EXISTS idx_disclosures_rule ON disclosures(rule);

-- 네이버 뉴스: 제목·링크·시각만(네이버 약관). fetched_at 21일 지나면 밤 작업이 지움
CREATE TABLE IF NOT EXISTS news (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL,
    title       TEXT NOT NULL,
    link        TEXT NOT NULL,
    pub_at      TEXT,
    fetched_at  TEXT NOT NULL,
    UNIQUE (code, link)
);
CREATE INDEX IF NOT EXISTS idx_news_code ON news(code, pub_at);

-- 정기공시(사업·반기·분기보고서, 감사보고서)를 본 종목: 그날 밤 job finance --queued가 재무를 다시 받는다
CREATE TABLE IF NOT EXISTS finance_refresh (
    code       TEXT PRIMARY KEY,
    rcept_no   TEXT,
    report_nm  TEXT,
    queued_at  TEXT NOT NULL,
    done_at    TEXT
);

-- 중요 공시 판정·알림·자동 코멘트 기록(같은 공시는 한 번만 알림)
CREATE TABLE IF NOT EXISTS alerts (
    rcept_no   TEXT PRIMARY KEY,
    code       TEXT,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL,                   -- good / hold / bad / status / none
    important  INTEGER NOT NULL DEFAULT 0,
    reasons    TEXT NOT NULL DEFAULT '[]',      -- JSON: visible / contract / dilution / status
    comment    TEXT,                            -- 자동 코멘트(줄바꿈으로 2~4줄)
    notified   INTEGER NOT NULL DEFAULT 0,      -- 알림을 냈는지
    muted      INTEGER NOT NULL DEFAULT 0       -- 음소거로 소리를 안 냈는지
);
