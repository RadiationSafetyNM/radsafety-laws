#!/bin/bash
# 법령 시행일 판본 일일 수집 — 법제처 API 등록 IP 가 있는 머신 한 대에서만(2026-11-26 부터 AWS 서버
# radsafety-sydney, 그 전에는 kimbi. 이전 절차 ops/oracle-vm/README.md). 2026-11-22 신설.
#
# 흐름: git pull → _collect_eflaw.py(새 스냅샷만) → _collect_attachments_effective.py(별표 판본,
#       LibreOffice 파싱) → 고시 판본·고시 별표 판본 → 바뀐 게 있으면 커밋·푸시 → GitHub Actions(update-laws.yml)가 push 로
#       발화해 청크 재생성·챗봇 DB 인입까지 한다. 바뀐 게 없으면 아무것도 안 한다(멱등).
# 왜 kimbi 인가: eflaw API 는 등록 IP 에서만 응답한다(CI 동적 IP 불가). Oracle VM 이 생기면 그리로.
# 설치: ops/systemd/ 의 유닛 2개를 ~/.config/systemd/user/ 에 두고
#       systemctl --user daemon-reload && systemctl --user enable --now radsafety-effective.timer
# 수동: bash scripts/daily_effective.sh
set -uo pipefail
cd "$(dirname "$0")/.."
log() { echo "[$(date '+%F %T')] $*"; }
# 실행 표지(2026-12-02) — 끝날 때 data/collect-status.json 에 "언제 돌았고 무엇이 실패했나"를 적어 매일 푸시한다.
# 바뀐 판본이 없는 날은 커밋이 없어 "안 돈 것"과 구별되지 않았다. radsafety-pwa 아침 점검이 이 파일의 시각을 본다.
WARN=()
warn() { WARN+=("$1"); log "⚠ $1"; }

git fetch -q origin && git merge -q --ff-only origin/main || { log "⛔ pull 실패 — 로컬 변경 확인 필요"; exit 1; }

python3 scripts/_collect_eflaw.py;                 rc1=$?
python3 scripts/_collect_attachments_effective.py; rc2=$?
# 고시(IP 무관)도 매일 — CI 는 주 1회이고 파싱 도구가 없다(2026-11-22)
GITHUB_TOKEN="${GITHUB_TOKEN:-$(gh auth token 2>/dev/null)}" python3 scripts/_collect_admrul_effective.py || warn "고시 판본 수집 실패"
python3 scripts/_collect_admrul_attachments_effective.py || warn "고시 별표 판본 수집 실패"
# 감시 목록 밖의 새 고시 후보(2026-11-27) — 파일에 적히면 푸시 때 notify-candidates.yml 이 텔레그램으로 알린다
python3 scripts/_admrul_new_watch.py || warn "새 고시 후보 조회 실패"
# 공포 전 개정(입법예고·행정예고, 2026-11-27) — 국민참여입법센터. 등록 IP 필요. 챗봇 「개정 예정」 화면이 이 파일을 읽는다
python3 scripts/_collect_prenotice.py || warn "입법예고·행정예고 수집 실패"
[ $rc1 -ne 0 ] && warn "법령 판본 수집 실패(종료코드 $rc1, 2=API 실패 — IP 등록 확인)"
[ $rc2 -ne 0 ] && warn "별표 판본 수집 실패(종료코드 $rc2)"
python3 - "$(hostname -s)" "${WARN[@]}" <<'PY'
import json, sys, datetime
kst = datetime.timezone(datetime.timedelta(hours=9))
json.dump({'at': datetime.datetime.now(kst).isoformat(timespec='seconds'), 'host': sys.argv[1], 'warnings': sys.argv[2:]},
          open('data/collect-status.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
PY

git add data/laws-effective data/attachments-effective data/admin-rules-effective
[ -f data/admrul-candidates.json ] && git add data/admrul-candidates.json
[ -f data/prenotice.json ] && git add data/prenotice.json data/prenotice-seen.json
git diff --cached --quiet && log "새 판본·새 후보 없음 — 실행 표지만 푸시"
n=$(git diff --cached --name-only | grep -c '@')
c=$(git diff --cached --name-only | grep -c admrul-candidates)
p=$(git diff --cached --name-only | grep -c 'prenotice.json')
git add data/collect-status.json
git commit -q -m "chore: 법령 시행일 판본 수집 $(date +%F) ($(hostname -s) 일일, 변경 ${n}건$([ "$c" -gt 0 ] && echo ' · 새 고시 후보')$([ "$p" -gt 0 ] && echo ' · 예고 갱신'))" \
    -m "scripts/daily_effective.sh — push 로 update-laws.yml 이 청크 재생성·DB 인입을 이어 한다."
# ssh push 가 끝나 놓고도 안 끝나는 일이 있어 timeout 후 원격 HEAD 로 판정한다
timeout 90 git push -q origin HEAD:main
[ "$(git ls-remote origin refs/heads/main | cut -f1)" = "$(git rev-parse HEAD)" ] \
    && log "✅ 푸시 완료 (${n}건)" || { log "⛔ 푸시 확인 실패"; exit 1; }
exit $(( rc1 | rc2 ))
