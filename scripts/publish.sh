#!/bin/bash
# Run by hand: copy the latest report into the dashboard and deploy it to production.
# Deploys the dashboard folder as it is on disk, including uncommitted changes.
set -e
DASH="$HOME/Desktop/SKILLS/junohub-dashboard"
cp "$HOME/vadodara-trend/data/report.json" "$DASH/public/vadodara-trends.json"
cd "$DASH"
vercel --prod
