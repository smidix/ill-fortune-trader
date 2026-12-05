#!/bin/sh
# Deploy the committed code (HEAD) to the Windows server. Secrets on the server (.env files) are left untouched.
# Usage: TRADER_SSH_HOST=<ssh host alias or user@host> deploy/deploy.sh [bridge|web|all]
set -e
cd "$(dirname "$0")/.."
what="${1:-all}"
rev="$(git rev-parse --short HEAD)"   # shown under Inställningar so you can see what is live
tmp=$(mktemp -d)
git archive --format=zip -o "$tmp/src.zip" HEAD bridge web deploy
scp -q -o BatchMode=yes "$tmp/src.zip" "$TRADER_SSH_HOST":C:/trader/src.zip
rm -rf "$tmp"
ssh -o BatchMode=yes "$TRADER_SSH_HOST" "powershell -NoProfile -ExecutionPolicy Bypass -Command \"Expand-Archive C:\\trader\\src.zip C:\\trader\\src -Force; & C:\\trader\\src\\deploy\\apply.ps1 $what $rev; Remove-Item C:\\trader\\src.zip, C:\\trader\\src -Recurse -Force\""
