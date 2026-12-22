#!/bin/bash
# Run by hand: copy the latest report into the dashboard and deploy it to production.
# Deploys the dashboard folder as it is on disk, including uncommitted changes.
set -e
DASH="$HOME/Desktop/SKILLS/junohub-dashboard"
# Always strip run errors: the dashboard serves this file to anyone, and errors describe how data is collected.
jq 'del(.coverage.gaps[].error)' "$HOME/vadodara-trend/data/report.json" > "$DASH/public/vadodara-trends.json.tmp"
mv "$DASH/public/vadodara-trends.json.tmp" "$DASH/public/vadodara-trends.json"
cd "$DASH"
vercel --prod
