#!/bin/sh
# Copy the closed days of byd-watch's log into data/ and push them.
#
# Runs from the server's checkout once a day. Today's file is still being
# written and is left for tomorrow. Only data/ is ever committed; a tree with
# uncommitted changes is left alone, since they may be someone's work.
set -eu
cd "$(dirname "$0")"
src=${BYD_LOGS:-/var/log/byd-watch}
today=$(date +%F)

if git status --porcelain --untracked-files=no | grep -q .; then
    echo "uncommitted changes in the checkout; not touching it" >&2
    exit 1
fi
git pull -q --rebase origin main

mkdir -p data
for f in "$src"/byd-*.jsonl; do
    [ -e "$f" ] || continue
    name=$(basename "$f")
    [ "$name" = "byd-$today.jsonl" ] && [ -z "${BYD_INCLUDE_TODAY:-}" ] && continue
    cmp -s "$f" "data/$name" || cp "$f" "data/$name"
done

git add data
if git diff --cached --quiet; then
    echo "nothing new"
    exit 0
fi
git commit -q -m "Daily data update $(date -d yesterday +%F)"
git push -q origin main
echo "pushed $(git rev-parse --short HEAD)"
