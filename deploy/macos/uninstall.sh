#!/bin/bash
# 황금키 자동 실행 해제(맥). pmset 깨우기는 따로: sudo pmset repeat cancel
set -uo pipefail
AGENTS="$HOME/Library/LaunchAgents"
for kind in morning night; do
  label="com.goldkey.$kind"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null && echo "해제: $label" || echo "등록돼 있지 않음: $label"
  rm -f "$AGENTS/$label.plist"
done
