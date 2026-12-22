#!/bin/bash
# Run by hand: pull the latest report, copy it into the dashboard and deploy it to production.
# Deploys the dashboard folder as it is on disk, including uncommitted changes.
# Signs in with a Vercel token kept outside every repo, so no `vercel login` is needed.
set -e
DASH="$HOME/Desktop/SKILLS/junohub-dashboard"
TOKEN_FILE="$HOME/.vercel-token-junohub"
VERCEL_TOKEN=$( { tr -d "[:space:]" < "$TOKEN_FILE"; } 2>/dev/null || true)
if [ -z "$VERCEL_TOKEN" ]; then
  echo "No Vercel token: create $TOKEN_FILE holding a token from https://vercel.com/account/tokens (then chmod 600 it). Nothing deployed." >&2
  exit 1
fi
git -C "$HOME/vadodara-trend" pull --ff-only
# Always strip run errors: the dashboard serves this file to anyone, and errors describe how data is collected.
jq 'del(.coverage.gaps[].error)' "$HOME/vadodara-trend/data/report.json" > "$DASH/public/vadodara-trends.json.tmp"
mv "$DASH/public/vadodara-trends.json.tmp" "$DASH/public/vadodara-trends.json"
cd "$DASH"
# The project link in .vercel/project.json already names the junohub team, so no --scope.
vercel --prod --token "$VERCEL_TOKEN"
