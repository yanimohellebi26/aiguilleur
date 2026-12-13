CLE=$(./aiguilleur cle --app assistant-support); echo $CLE
curl -s localhost:8400/sante | jq -c
curl -s localhost:8400/v1/models -H "Authorization: Bearer $CLE" | jq -r '.data[].id' | paste -sd ' '
Q=$(jq -nc --arg q "Comment changer mon adresse de facturation ? ($(date +%T))" '{model: "aquilon-moyen", temperature: 0, messages: [{role: "user", content: $q}]}')
curl -s localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d "$Q" | jq
curl -s localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d "$Q" | jq -c '.aiguilleur | {verdict, appel_id, passerelle_ms}'
curl -s localhost:8400/v1/chat/completions -H "Authorization: Bearer oct_cle_inventee" -H "Content-Type: application/json" -d "$Q" -w '  HTTP %{http_code}\n'
curl -s localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d '{"model": "boree-penseur", "messages": [{"role": "user", "content": "Bonjour"}]}' -w '  HTTP %{http_code}\n'
curl -sN localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d '{"model": "auto", "stream": true, "messages": [{"role": "user", "content": "Bonjour"}]}' | cut -c1-118
