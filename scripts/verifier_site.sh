#!/usr/bin/env bash
# Vérifie le site publié : code HTTP de chaque fichier, et qu'il ne contient ni clé d'API, ni adresse, ni PLAN.md.
set -u
SITE="${1:-https://aiguilleur-indol.vercel.app}"
for chemin in / /index.html /app.js /donnees.js /style.css /aiguille.svg /polices/overpass-latin-wght-normal.woff2 \
              /polices/overpass-mono-latin-wght-normal.woff2 /PLAN.md /enregistrement.json; do
  printf '%-52s %s\n' "$chemin" "$(curl -s -o /dev/null -w '%{http_code}  %{content_type}  %{size_download} octets' "$SITE$chemin")"
done
contenu=$(curl -s "$SITE/" "$SITE/app.js" "$SITE/donnees.js")
printf 'clés oct_ : %s ; adresses électroniques : %s\n' \
  "$(grep -oE 'oct_[a-z0-9-]+_[0-9a-f]{6,}' <<<"$contenu" | wc -l)" \
  "$(grep -oE '[[:alnum:]._+-]+@[[:alnum:]-]+\.[[:alnum:].]+' <<<"$contenu" | wc -l)"
