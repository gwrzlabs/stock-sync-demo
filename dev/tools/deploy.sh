#!/bin/sh
# Deploys the last commit to Vercel production. Only committed files go up: the script exports HEAD into a
# temporary folder, so local data, notes and the virtualenv stay on this machine.
# Needs a logged-in Vercel CLI and .vercel/project.json from `vercel link`. Set VERCEL to use a local CLI binary.
set -e
cd "$(dirname "$0")/../.."
[ -f .vercel/project.json ] || { echo "Run 'vercel link' first: .vercel/project.json is missing." >&2; exit 1; }
out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
git archive HEAD | tar -x -C "$out"
mkdir -p "$out/.vercel" && cp .vercel/project.json "$out/.vercel/"
cd "$out"
${VERCEL:-npx --yes vercel} deploy --prod --yes </dev/null
