#!/bin/bash
# Publish wordtools to wikipi.
# The Pi isn't signed in to GitHub, so changes flow one way:
#   edit on the desktop -> git commit -> git push -> ./deploy.sh
# deploy.sh makes the Pi `git pull` the public repo into /srv/apps/wordtools, rebuilds the image
# and restarts the container. Never edit files on the Pi: its clone only fast-forwards.
#
#   ./deploy.sh             pull, rebuild, restart, wait for /api/health
#   DRY_RUN=1 ./deploy.sh   show what the Pi would pull
set -euo pipefail
cd "$(dirname "$0")"

HOST="${WORDTOOLS_HOST:-wikipi@wikipi.local}"
DEST="${WORDTOOLS_DEST:-/srv/apps/wordtools}"
COMPOSE_DIR="${COMPOSE_DIR:-/srv/compose}"
HEALTH="${WORDTOOLS_HEALTH:-http://wikipi.local/words/api/health}"
BRANCH=master
SSH=(ssh -o HostKeyAlias=192.168.1.65 "$HOST")

if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes. Commit and push them first:" >&2
  git status --short >&2
  exit 1
fi
git fetch -q origin
if [ "$(git rev-parse HEAD)" != "$(git rev-parse "origin/$BRANCH")" ]; then
  echo "Your $BRANCH isn't the same as origin/$BRANCH. Push (or pull) first: $(git status -sb | head -1)" >&2
  exit 1
fi

if [ -n "${DRY_RUN:-}" ]; then
  "${SSH[@]}" "cd $DEST && git fetch -q origin && echo 'Commits the Pi would pull:' && git log --oneline HEAD..origin/$BRANCH && git diff --stat HEAD origin/$BRANCH"
  exit 0
fi

"${SSH[@]}" "set -e
cd $DEST && git pull -q --ff-only origin $BRANCH && echo \"wikipi is at \$(git log --oneline -1)\"
cd $COMPOSE_DIR && docker compose build -q wordtools && docker compose up -d wordtools"

printf 'Waiting for %s ' "$HEALTH"
for _ in $(seq 1 30); do
  if curl -fsS -m 3 -o /dev/null "$HEALTH"; then echo "OK"; exit 0; fi
  printf '.'; sleep 2
done
echo " no answer after 60 s. Check: ssh wikipi@wikipi.local 'cd $COMPOSE_DIR && docker compose logs --tail 50 wordtools'" >&2
exit 1
