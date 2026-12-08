# 맥 자동 실행 (launchd)

윈도우로 옮기면 같은 명령을 작업 스케줄러에 등록한다(`python -m goldkey auto morning|night`).

| 언제 | 명령 | 하는 일 |
| --- | --- | --- |
| 평일 08:10 | `auto morning` | 장 운영일이면 ⓐ `job stocks`(종목 목록) ⓑ `job finance --screen-only`(재무 판정, DART 호출 없음) ① `job daily`(밤에 빠진 전날 봉, 새 상장 백필) ② `job base-close`(오늘 기준가가 없으면 5분마다, 08:55까지) ③ 주도센터 앱(16:00 장 마감 스냅샷 뒤 스스로 닫힘) |
| 평일 20:30 | `auto night` | 장 운영일이면 `job daily`, 그 주 마지막 장 운영일(보통 금요일)이면 이어서 `job finance`(DART 재무·감사의견) |

- 주말·휴장일(config `market.holidays`)은 아무것도 안 한다.
- 실패하면 맥 알림이 뜬다. 아침·밤 작업이 겹치면 `data/auto.lock`으로 차례를 지킨다.
- 앱이 떠 있는 동안은 `caffeinate -d -i -s`가 맥과 화면이 잠들지 않게 한다(밤 작업은 `-i -s`).
- 설정은 config.yaml `auto:` 절.

## 등록·해제
```
deploy/macos/install.sh      # 등록(다시 실행해도 됨: 템플릿을 다시 채워 덮어씀)
deploy/macos/uninstall.sh    # 해제
launchctl print gui/$(id -u)/com.goldkey.morning | grep -E 'state|runs|last exit'
```

## 로그
- `logs/auto-YYYYMMDD.log`: 단계별 진행과 작업 출력
- `logs/launchd-morning.log`, `logs/launchd-night.log`: launchd가 받은 표준 출력(앱 로그 포함)

## 아침에 맥 깨우기 (관리자 암호 필요, 터미널에 직접 붙여 넣기)
```
sudo pmset repeat wakeorpoweron MTWRF 08:08:00   # 평일 08:08 깨우기(08:10 실행 직전)
pmset -g sched                                    # 확인
sudo pmset repeat cancel                          # 해제
```
- `pmset repeat` 깨우기는 하루 한 번만 걸 수 있다. 20:30 밤 작업은 그 시각에 맥이 깨어 있어야 제시간에 돈다.
  **시스템 설정 > 배터리 > 옵션(또는 전원 어댑터)에서 '전원 어댑터 연결 시 디스플레이가 꺼져 있을 때 자동으로 잠자기 방지'를 켜면**
  전원이 연결된 맥은 20:30에도 깨어 있어 밤 작업이 제시간에 돈다.
- 잠들어 있었으면 launchd가 깨어난 뒤 밤 작업을 한 번 돌리고, 아침 작업 ①도 빠진 봉을 채운다(약 13분, 08:25쯤 끝).
