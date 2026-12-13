# Aiguilleur : une passerelle LLM sur Cassandra et Redis

Projet du cours de bases de données NoSQL (M2 IASD, Paris Dauphine-PSL).

Aiguilleur se place entre les applications d'une entreprise et les fournisseurs de modèles de langage.
Pour chaque appel, la passerelle vérifie la clé d'API, applique un quota et le budget de l'équipe,
choisit le modèle (le moins cher pour la tâche, avec repli en cas de panne), ressert une réponse déjà
calculée si possible, puis consigne l'appel. Redis porte tout ce qui est consulté à chaque appel
(profils, quotas, budgets en cours, index du catalogue, cache, sessions, classements). Cassandra garde
la référence (comptes, clés, catalogue) et le journal des appels. Les fournisseurs sont simulés.

Le rapport est dans `rapport/rapport.pdf`. Un site de relecture, qui rejoue les écrans à partir d'une
exécution enregistrée, est en ligne : <https://aiguilleur-indol.vercel.app>.

## Prérequis

- Python 3.11 ou plus récent (testé avec 3.13)
- Docker, pour Redis (et pour l'étude distribuée)
- Cassandra 4.1 ou 5.0 sur `127.0.0.1:9042`. Sans Cassandra local, `scripts/services.sh demarrer cassandra`
  en lance un dans Docker.

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
scripts/services.sh demarrer          # Redis 8.0 sur 127.0.0.1:6380, journal AOF
```

La configuration vient de variables d'environnement. Les valeurs par défaut conviennent à une
installation locale ; pour les changer, copier `.env.example` en `.env`. Ce fichier n'est pas versionné :
c'est là que vont un mot de passe ou un jeton Astra DB, jamais dans le code.

## Ordre d'exécution

```bash
./aiguilleur schema creer                     # keyspace, type, tables, index (fichiers cql/)
./aiguilleur donnees generer --taille moyen   # jeu reproductible (graine fixe) dans data/moyen/
./aiguilleur donnees charger --taille moyen
./aiguilleur donnees controler --taille moyen
./aiguilleur redis initialiser                # catalogue, budgets et classements copiés depuis Cassandra
./aiguilleur etat                             # vérifier que tout est en place
```

Ensuite, dans l'ordre :

| Étape | Commande |
|---|---|
| Notebooks (construits depuis `notebooks/sources/`, puis exécutés) | `.venv/bin/python outils/notebooks.py` |
| Scénarios d'intégration S1 à S11 | `./aiguilleur scenario tous` |
| Expériences E1 à E6 (banc à part, résultats dans `resultats/`) | `./aiguilleur experience toutes` |
| Étude distribuée D1 à D5 (conteneurs jetables, une quinzaine de minutes) | `./aiguilleur etude toutes` |
| Tests | `.venv/bin/python -m pytest -q` |
| Interface de démonstration (Streamlit, http://127.0.0.1:8501) | `./aiguilleur interface` |

`./aiguilleur --help` liste les autres commandes (`appel`, `modele chercher`, `journal`, `usage`, `budget`,
`classement`, `trafic`, `reconcilier`…).

## Interface

`./aiguilleur interface` démarre le serveur et ouvre http://127.0.0.1:8501 dans le navigateur (Ctrl-C pour
arrêter ; `--sans-navigateur` pour ne pas l'ouvrir). `streamlit run interface/app.py` et
`python interface/app.py` marchent aussi, depuis n'importe quel dossier : lancés avec un Python qui n'a
pas `cassandra-driver` ni `redis` (conda, système), ils se relancent avec celui de `.venv`. L'interface
ne contient aucune règle métier : chaque écran appelle les fonctions du paquet `aiguilleur`, les mêmes que
la ligne de commande.

| Écran | Ce qu'il montre |
|---|---|
| Vue d'ensemble | le chemin d'un appel à travers les deux bases ; trois mesures des essais de charge ; contenu de Redis et tables Cassandra |
| Console d'appel | un appel et sa trace, opération par opération, puis ce que chaque base contient pour cet appel |
| Trafic en direct | des applications simulées en parallèle ; compteurs, derniers appels, fournisseurs suspendus, sessions (Redis seul, rafraîchi toutes les 2 s) ; panne simulée d'un fournisseur |
| Historique et coûts | le journal Cassandra par application, par modèle (et statut), par équipe et par mois, avec la requête CQL |
| Catalogue et classements | recherche multicritère dans les index Redis ; classements sur plusieurs jours |
| Laboratoire | arrêt de la passerelle entre deux écritures puis réconciliation ; appels simultanés sur un budget presque épuisé |
| Traces d'agents (partie 2) | exécution de l'agent de démonstration ; arbre de la trace et diagramme de Gantt ; outils du jour |
| Essais de charge (partie 2) | débit atteint et durée ajoutée par la passerelle selon le nombre de clients, pour chaque profil de charge |

La console, le laboratoire et la vue d'ensemble dessinent le trajet de l'appel comme le tableau de
contrôle d'un poste d'aiguillage. Chaque étape a la couleur de la base qui la sert et s'allume quand
l'appel la franchit ; une réponse en cache prend la bifurcation, un refus ou un arrêt simulé coupe la voie.

## Site de relecture

<https://aiguilleur-indol.vercel.app> montre les mêmes écrans sans serveur ni base : le navigateur
rejoue un fichier enregistré pendant une exécution locale. Les appels de la console, les arrêts du
laboratoire, le trafic pendant une panne et les traces d'agents viennent tous de cette exécution. Le site
ne contient ni clé d'API ni secret.

| Étape | Commande |
|---|---|
| Enregistrer une exécution (banc à part, supprimé ensuite) | `./aiguilleur vitrine enregistrer` |
| Construire le site statique dans `site/dist` | `./aiguilleur vitrine construire` |
| Publier sur Vercel, puis vérifier les codes HTTP | `scripts/publier_site.sh`, `scripts/verifier_site.sh` |

`docs/mise_en_ligne.md` décrit le site et la mise en ligne de l'application elle-même (Astra DB, Redis
Cloud, Streamlit Community Cloud), prête à brancher par variables d'environnement.

## Partie 2 : API, traces d'agents, essais de charge

Ajoutée après la partie 1, sans changer le traitement d'un appel. Détails, protocole et chiffres dans
`docs/partie2.md`.

| Ajout | Commandes |
|---|---|
| API compatible avec celle d'OpenAI (`/v1/chat/completions`, `/v1/models`, sessions, traces) : une application se branche en changeant l'adresse de base et la clé | `./aiguilleur serveur` (http://127.0.0.1:8400/v1), `./aiguilleur cle --app <application>` |
| Connecteurs vers de vrais fournisseurs (protocoles Chat Completions et Messages), activés seulement par un fichier de réglages et des clés dans `.env` ; sans eux, tout reste simulé | `./aiguilleur connecteurs lister\|inscrire`, `./aiguilleur faux-fournisseur` |
| Traces d'agents : arbre des étapes, des appels de modèle et des appels d'outils, dans Cassandra (`cql/06_traces.cql`) et Redis ; écran « Traces d'agents » de l'interface | `./aiguilleur agent`, `./aiguilleur trace`, `./aiguilleur outils` |
| Essais de charge de l'API : débit, durée ajoutée par la passerelle, part servie par le cache (`resultats/charge_*`) | `./aiguilleur charge` |

Sur une base déjà installée avec la partie 1, `./aiguilleur schema creer` ajoute les deux tables des
traces (les autres sont déjà là). Aucun appel payant n'est possible sans une clé posée exprès dans
une variable `AIGUILLEUR_CLE_<FOURNISSEUR>` ; les variables usuelles (`OPENAI_API_KEY`…) ne sont pas lues.

## Organisation

```
cql/                 schéma CQL (keyspace, type, tables, index, évolution, traces)
src/aiguilleur/
  cassandra_db/      requêtes CQL, une fonction par besoin
  redis_db/          structures Redis : contrôle, catalogue et index, cache, sessions, classements
  services/          passerelle, administration, consultation, synchronisation, traces d'agents
  simulation/        générateur du jeu de données, chargement, fournisseurs simulés, agent de démonstration
  experiences/       expériences E1 à E6, essais de charge (partie 2)
  api/               API HTTP compatible OpenAI (partie 2)
  connecteurs/       appels aux vrais fournisseurs, réglages, faux fournisseur local (partie 2)
  etude/             étude d'architecture distribuée D1 à D5
  scenarios.py       scénarios d'intégration
  vitrine/           enregistrement d'une exécution et construction du site de relecture
  cli.py             ligne de commande ./aiguilleur (cli_partie2.py : commandes de la partie 2)
notebooks/           notebooks exécutés (.ipynb) et leurs sources (.py)
interface/           interface Streamlit (app.py : navigation ; ecrans.py : les écrans)
config/              réglages des fournisseurs réels (modèle à compléter, démonstration locale)
docs/                documentation de la partie 2 et de la mise en ligne
site/                site de relecture : modèle (HTML, CSS, JS), enregistrement, site construit (dist/)
tests/               tests pytest
resultats/           mesures (CSV) et figures des expériences
captures/            captures d'écran des exécutions, rangées par thème
scripts/             démarrage des services, rejeu des captures, sessions cqlsh et redis-cli
outils/              capture d'écran d'une commande ou de l'interface, construction des notebooks
rapport/             rapport (LaTeX et PDF)
```

## Remarques

- `cqlsh` ne fonctionne pas avec Python 3.12 ou plus récent. Si besoin :
  `export CQLSH_PYTHON=/usr/bin/python3` (un Python 3.8 à 3.11).
- Docker installé par snap ne lit pas les fichiers hors du dossier personnel : `scripts/services.sh`
  passe donc le fichier compose sur l'entrée standard.
- Les expériences et l'étude n'écrivent jamais dans le keyspace `aiguilleur` ni dans la base Redis 0.
- Les clés d'API du jeu de données sont fictives et dérivées de la graine.
- Les captures se refont avec `scripts/rejouer_captures.sh` (outil `outils/capture`, qui exécute la
  commande dans un pseudo-terminal et enregistre l'image). Celles de l'interface
  (`scripts/rejouer_captures.sh interface`) passent par Chrome sans fenêtre, piloté par
  `outils/capture_web.mjs` (Node 22 ou plus, rien à installer).
