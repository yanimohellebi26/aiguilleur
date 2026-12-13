#!/usr/bin/env bash
# Publie site/dist (./aiguilleur vitrine construire) dans le projet Vercel « aiguilleur », offre gratuite.
# Le projet est désigné par VERCEL_ORG_ID et VERCEL_PROJECT_ID, sinon par .vercel/project.json, qui n'est
# pas versionné. La connexion au compte est celle de la ligne de commande Vercel (vercel login).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [ -z "${VERCEL_PROJECT_ID:-}" ]; then
    VERCEL_ORG_ID=$(python3 -c 'import json; print(json.load(open(".vercel/project.json"))["orgId"])')
    VERCEL_PROJECT_ID=$(python3 -c 'import json; print(json.load(open(".vercel/project.json"))["projectId"])')
    export VERCEL_ORG_ID VERCEL_PROJECT_ID
fi
[ -f site/dist/index.html ] || { echo "site/dist vide : lancer d'abord ./aiguilleur vitrine construire" >&2; exit 1; }
npx --yes vercel@latest deploy site/dist --prod --yes 2>&1 | sed 's/\x1b\[[0-9;?]*[a-zA-Z]//g' | grep -v '^\s*$'
