export AIGUILLEUR_CLE_LOCAL=cle-locale-de-demonstration
./aiguilleur serveur --connecteurs config/connecteurs.demo.toml --sans-acces &
sleep 4
CLE=$(./aiguilleur cle --app assistant-support)
curl -s localhost:8400/v1/models -H "Authorization: Bearer $CLE" | jq -c '.data[] | select(.aiguilleur) | {id, owned_by, nature: .aiguilleur.nature}'
curl -s localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d '{"model": "local-messages", "messages": [{"role": "system", "content": "Réponds en une phrase."}, {"role": "user", "content": "Où trouver mes factures ?"}]}' | jq '{model, texte: .choices[0].message.content, usage, aiguilleur: (.aiguilleur | {verdict, fournisseur, passerelle_ms, latence_fournisseur_ms})}'
kill %1; sleep 1
