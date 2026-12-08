#!/bin/bash
# 황금키 자동 실행 등록(맥, launchd LaunchAgent). 해제는 uninstall.sh.
#   아침 평일 08:10  python -m goldkey auto morning  (job daily → base-close → 주도센터 앱)
#   밤   평일 20:30  python -m goldkey auto night    (job daily)
# 로그: logs/launchd-morning.log, logs/launchd-night.log, logs/auto-YYYYMMDD.log
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
LOGS="$ROOT/logs"
AGENTS="$HOME/Library/LaunchAgents"
UV="$(command -v uv || true)"
if [ -z "$UV" ]; then
  echo "uv를 찾지 못했습니다(PATH 확인)." >&2
  exit 1
fi
mkdir -p "$LOGS" "$AGENTS"

for kind in morning night; do
  label="com.goldkey.$kind"
  dst="$AGENTS/$label.plist"
  sed -e "s#{{UV}}#$UV#g" -e "s#{{ROOT}}#$ROOT#g" -e "s#{{LOGS}}#$LOGS#g" "$HERE/$label.plist.in" > "$dst"
  plutil -lint "$dst" >/dev/null
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$dst"
  echo "등록: $label → $dst"
done

echo
echo "확인: launchctl print gui/$(id -u)/com.goldkey.morning | grep -E 'state|runs'"
echo "아침에 맥을 깨우려면(관리자 암호 필요, 직접 붙여 넣기):"
echo "  sudo pmset repeat wakeorpoweron MTWRF 08:08:00"
