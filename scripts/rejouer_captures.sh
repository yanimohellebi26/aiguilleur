#!/usr/bin/env bash
# Refait les captures d'écran du rapport, rangées par thème dans captures/.
#
#   scripts/rejouer_captures.sh              tout (une trentaine de minutes)
#   scripts/rejouer_captures.sh etude tests  seulement ces groupes
#
# Groupes : environnement cassandra redis scenarios notebooks etude tests interface
# Partie 2 (à nommer explicitement) : api traces charge tests_partie2
# Écrans et mise en ligne (à nommer explicitement) : interface_complete site mise_en_ligne tests_finaux
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export CQLSH_PYTHON="${CQLSH_PYTHON:-/usr/bin/python3}"   # cqlsh ne démarre pas avec le Python 3.13 de conda
cap() { outils/capture "$@"; }
s=scripts/sessions

environnement() {
    cap -g 01_environnement "Services : le conteneur Redis du projet" -- \
        docker ps --filter name=aiguilleur- --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
    cap -g 01_environnement "État des deux bases" -- ./aiguilleur etat
}
cassandra() {
    cap -g 02_cassandra --saisie $s/requetes.cql --depuis "Connected to" "Requêtes CQL du projet dans cqlsh" -- cqlsh
}
redis() {
    cap -g 03_redis --saisie $s/structures.redis --depuis "127.0.0.1:6379>" "Structures Redis du projet dans redis-cli" -- \
        docker exec -it aiguilleur-redis redis-cli
}
scenarios() {
    for n in S1 S4 S7 S9; do cap -g 04_scenarios "Scénario $n" -- ./aiguilleur scenario $n; done
}
notebooks() {
    for n in 01 02 03 04; do cap -g 05_notebooks "Exécution du notebook $n" -- .venv/bin/python outils/notebooks.py $n; done
}
etude() {
    cap -g 06_etude "Étude d'architecture distribuée D1 à D5" -- ./aiguilleur etude toutes
    ./aiguilleur etude D5 --garder > /dev/null
    cap -g 06_etude --saisie $s/d5_cluster.redis --depuis "127.0.0.1:6379>" "Redis Cluster : une transaction du projet" -- \
        docker exec -it aiguilleur-etude-cluster-3 redis-cli
    .venv/bin/python -c "from aiguilleur.etude import conteneurs; conteneurs.tout_supprimer()" 2>/dev/null \
        || PYTHONPATH=src .venv/bin/python -c "from aiguilleur.etude import conteneurs; conteneurs.tout_supprimer()"
}
tests() {
    cap -g 07_tests "Tests" -- .venv/bin/python -m pytest -q
}
interface() {
    # le serveur tourne pendant que Chrome (sans fenêtre) photographie les écrans ; sa sortie est capturée à l'arrêt.
    # Port à part (8599) : une interface déjà ouverte sur 8501 n'est ni gênée ni arrêtée.
    local port=8599
    cap -g 08_interface "Interface : démarrage du serveur Streamlit" -- \
        timeout -s INT 600 ./aiguilleur interface --port $port --sans-navigateur > /dev/null &
    for _ in $(seq 120); do [ "$(curl -s http://127.0.0.1:$port/_stcore/health)" = ok ] && break; sleep 0.5; done
    cap -g 08_interface "Interface : captures des cinq écrans dans Chrome" -- \
        node outils/capture_web.mjs --url http://127.0.0.1:$port --scenario $s/interface.json --groupe 08_interface
    pkill -INT -f "[s]treamlit run .*interface/app.py --server.port $port"   # ce serveur seulement
    wait
}

# --- Partie 2 (docs/partie2.md) ------------------------------------------------
# Les serveurs tournent en arrière-plan pendant les sessions ; leur journal est capturé à l'arrêt.
attendre_url() { for _ in $(seq 120); do curl -sf "$1" > /dev/null && return; sleep 0.5; done; }
api() {
    local g=09_api_openai
    cap -g $g "Serveur de l'API : journal des requêtes de la démonstration" -- ./aiguilleur serveur > /dev/null &
    attendre_url http://127.0.0.1:8400/sante
    cap -g $g --saisie $s/api_openai.sh "API compatible OpenAI : appels avec curl"
    cap -g $g --saisie $s/api_quota.sh "API compatible OpenAI : quota dépassé, réponse 429"
    pkill -INT -f "m aiguilleur serveur"; wait
    cap -g $g "Faux fournisseur local : requêtes reçues des connecteurs" -- \
        ./aiguilleur faux-fournisseur --port 9100 --latence 120 > /dev/null &
    sleep 2
    cap -g $g --saisie $s/connecteurs.sh "Connecteurs : inventaire des fournisseurs réels et inscription de la démonstration"
    cap -g $g --saisie $s/connecteurs_appels.sh "Connecteurs : appel sans clé (repli), puis appels réels au fournisseur local"
    cap -g $g --saisie $s/api_connecteurs.sh "API : requête au format OpenAI servie par un fournisseur au protocole Messages"
    pkill -INT -f "m aiguilleur faux-fournisseur"; wait
}
traces() {
    local g=10_traces port=8599
    cap -g $g "Schéma : ajout des deux tables de traces (06_traces.cql)" -- ./aiguilleur schema creer
    cap -g $g "Agent de démonstration : une exécution et l'arbre de sa trace" -- ./aiguilleur agent --graine 4
    cap -g $g "Agent de démonstration : dix exécutions" -- ./aiguilleur agent --executions 10 --graine 100 --bilan
    cap -g $g "Outils du jour : palmarès Redis et derniers appels dans Cassandra" -- ./aiguilleur outils --outil lire_compte
    cap -g $g --saisie $s/traces_bases.sh \
        "Traces dans les deux bases : partition Cassandra, classement et spans en cours dans Redis"
    cap -g $g "Interface : serveur Streamlit pour l'écran des traces" -- \
        timeout -s INT 600 ./aiguilleur interface --port $port --sans-navigateur > /dev/null &
    attendre_url http://127.0.0.1:$port/_stcore/health
    cap -g $g "Interface : capture de l'écran des traces dans Chrome" -- \
        node outils/capture_web.mjs --url http://127.0.0.1:$port --scenario $s/traces.json --groupe $g
    pkill -INT -f "[s]treamlit run .*interface/app.py --server.port $port"
    wait
}
charge() {
    cap -g 11_charge --colonnes 150 "Essais de charge de l'API : profil complet" -- ./aiguilleur charge
}
tests_partie2() {
    cap -g 12_tests "Tests : suite complète, parties 1 et 2" -- .venv/bin/python -m pytest -q
}

# --- Écrans complets, site de relecture, mise en ligne (docs/mise_en_ligne.md) -------
interface_complete() {
    local g=13_interface port=8599
    cap -g $g "Polices : récupération d'Overpass et d'Overpass Mono (licence OFL)" -- bash -c \
        'mkdir -p /tmp/polices && cd /tmp/polices && npm pack @fontsource-variable/overpass @fontsource-variable/overpass-mono 2>&1 | tail -4'
    cap -g $g "Interface : démarrage du serveur Streamlit" -- \
        timeout -s INT 900 ./aiguilleur interface --port $port --sans-navigateur > /dev/null &
    attendre_url http://127.0.0.1:$port/_stcore/health
    cap -g $g "Interface : parcours de tous les écrans, parties 1 et 2" -- \
        node outils/capture_web.mjs --url http://127.0.0.1:$port --scenario $s/interface_complete.json --groupe $g
    pkill -INT -f "[s]treamlit run .*interface/app.py --server.port $port"
    wait
}
site() {
    local g=14_site port=8610
    cap -g $g --colonnes 150 "Site de relecture : enregistrement d'une exécution locale sur un banc à part" -- \
        ./aiguilleur vitrine enregistrer
    cap -g $g --colonnes 120 "Site de relecture : construction des pages statiques" -- ./aiguilleur vitrine construire
    cap -g $g "Site : serveur local des pages construites" -- \
        timeout -s INT 900 .venv/bin/python -m http.server $port --bind 127.0.0.1 --directory site/dist > /dev/null &
    attendre_url http://127.0.0.1:$port/
    cap -g $g "Site : aucune erreur dans la console de Chrome, écran par écran" -- bash -c \
        "for e in accueil console laboratoire trafic historique catalogue traces charge; do
             echo \"\$e : \$(node outils/console_chrome.mjs 'http://127.0.0.1:$port/?'\$e'#'\$e | wc -l) message(s)\"; done"
    cap -g $g "Site : parcours des écrans servis en local" -- \
        node outils/capture_web.mjs --url http://127.0.0.1:$port --scenario $s/site.json --groupe $g
    cap -g $g "Site : parcours à la largeur d'un téléphone, en local" -- \
        node outils/capture_web.mjs --url http://127.0.0.1:$port --scenario $s/site_telephone.json --groupe $g \
        --largeur 390 --hauteur 844 --echelle 2
    pkill -INT -f "^\.venv/bin/python -m [h]ttp.server $port"     # le serveur seul, pas la capture qui l'enveloppe
    wait
}
mise_en_ligne() {
    local g=15_mise_en_ligne url=https://aiguilleur-indol.vercel.app
    cap -g $g --colonnes 140 "Mise en ligne : publication du site statique dans le projet Vercel aiguilleur" -- scripts/publier_site.sh
    cap -g $g --colonnes 120 "Mise en ligne : codes HTTP du site publié et contrôle du contenu" -- scripts/verifier_site.sh $url
    cap -g $g "Mise en ligne : parcours des écrans du site publié" -- \
        node outils/capture_web.mjs --url $url --scenario $s/site.json --groupe $g
    cap -g $g "Mise en ligne : le site publié à la largeur d'un téléphone" -- \
        node outils/capture_web.mjs --url $url --scenario $s/site_telephone.json --groupe $g --largeur 390 --hauteur 844 --echelle 2
}
tests_finaux() {
    cap -g 16_tests "Tests : suite complète, écrans et site de relecture compris" -- .venv/bin/python -m pytest -q
}

groupes=("$@")
[ ${#groupes[@]} -eq 0 ] && groupes=(environnement cassandra redis scenarios notebooks etude tests interface)
for g in "${groupes[@]}"; do "$g"; done
