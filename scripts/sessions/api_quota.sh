CLE=$(./aiguilleur cle --app prototype-vocal)
B='{"model": "aquilon-petit", "max_tokens": 20, "messages": [{"role": "user", "content": "Un mot pour dire bonjour"}]}'
for i in $(seq 35); do curl -s -o /dev/null -w '%{http_code}\n' localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d "$B"; done | sort | uniq -c
curl -si localhost:8400/v1/chat/completions -H "Authorization: Bearer $CLE" -H "Content-Type: application/json" -d "$B" | grep -iE '^(HTTP|retry-after|x-aiguilleur)|error'
