#!/usr/bin/env bash
# Démarre, arrête ou inspecte les services de données du projet (Docker Compose).
#
#   scripts/services.sh demarrer            Redis dédié (port 6380)
#   scripts/services.sh demarrer cassandra  Redis + un nœud Cassandra (si aucun Cassandra local)
#   scripts/services.sh etat
#   scripts/services.sh arreter             arrête les conteneurs, conserve les volumes
#
# Le fichier compose est passé par l'entrée standard : un Docker installé par snap ne peut pas
# lire un fichier situé hors du dossier personnel (« permission denied »).
set -euo pipefail
racine="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
compose() { docker compose -p aiguilleur -f - "$@" < "$racine/docker-compose.yml"; }

case "${1:-etat}" in
    demarrer)
        if [ "${2:-}" = "cassandra" ]; then compose --profile cassandra up -d; else compose up -d redis; fi
        ;;
    arreter)
        compose --profile cassandra stop
        ;;
    etat)
        docker ps -a --filter name=aiguilleur- --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
        ;;
    *)
        echo "usage : $0 demarrer [cassandra] | arreter | etat" >&2
        exit 2
        ;;
esac
