S=$(./aiguilleur trace | grep -oE '[0-9a-f-]{36}' | head -1); echo $S
cqlsh -k aiguilleur -e "SELECT toTimestamp(span_id) AS debut, type, nom, acteur, statut, duree_ms, tokens, parent_id FROM spans_par_session WHERE session_id = $S"
docker exec aiguilleur-redis redis-cli ZREVRANGE aiguilleur:classement:outils_erreurs:$(date -u +%F) 0 -1 WITHSCORES
./aiguilleur agent --graine 300 --acceleration 1 > /dev/null &
for i in $(seq 100); do K=$(docker exec aiguilleur-redis redis-cli --scan --pattern 'aiguilleur:trace:*:ouverts'); [ -n "$K" ] && break; sleep 0.1; done; echo $K
sleep 1; docker exec aiguilleur-redis redis-cli HGETALL $K
wait; docker exec aiguilleur-redis redis-cli EXISTS $K
