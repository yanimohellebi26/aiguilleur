# Mise en ligne

Aiguilleur se montre hors de cette machine de deux façons. Un site statique, en ligne, rejoue une exécution enregistrée. L'application elle-même peut aussi tourner sur des bases hébergées : le code est prêt, mais il faut ouvrir trois comptes, ce qui n'est pas fait.

## 1. Le site de relecture (en ligne)

Adresse : <https://aiguilleur-indol.vercel.app>, projet Vercel `aiguilleur`, offre gratuite.

Le site reprend les écrans de l'interface Streamlit, avec la même identité visuelle : vue d'ensemble, console, laboratoire, trafic, historique, catalogue, traces d'agents et essais de charge. Il n'a ni serveur ni base derrière lui. Il rejoue un fichier enregistré pendant une vraie exécution locale.

### Ce que contient l'enregistrement

`./aiguilleur vitrine enregistrer` (une minute environ) crée un banc à part, le keyspace `aiguilleur_vitrine` et la base Redis 12, et y charge le jeu de données « moyen ». Puis il fait travailler la vraie passerelle :

| Écran | Ce qui a été exécuté |
|---|---|
| Console | cinq appels : servi par un fournisseur, la même requête reprise du cache, un refus (modèle non autorisé), un repli pendant une panne de fournisseur, un arrêt simulé après la réponse du fournisseur |
| Laboratoire | un arrêt à chacun des cinq points possibles, avec l'état des deux bases avant et après la réconciliation ; huit appels simultanés sur un budget qui en couvre deux |
| Traces d'agents | trois exécutions de l'agent de démonstration, arbre complet des spans |
| Trafic | 420 appels de six clients, panne d'un fournisseur au bout de 5 s ; Redis relevé chaque seconde |
| Historique, catalogue | lectures du journal Cassandra et des index Redis après tout cela |
| Essais de charge | les mesures de `./aiguilleur charge` (`resultats/charge_mesures.csv`) |

Le banc est supprimé à la fin. Le keyspace principal et les autres keyspaces ne sont pas touchés.

Le fichier `site/enregistrement.json` garde ce que les écrans affichent : traces, durées mesurées, panneaux SVG, tables. Des clés de démonstration, il ne garde que les huit premiers caractères de leur empreinte SHA-256, comme la trace de l'interface. `verifier_publiable` refuse toute clé d'API, adresse électronique ou mot de passe, une première fois avant d'écrire l'enregistrement, puis sur chaque fichier du site à la construction.

### Construire et publier

```bash
./aiguilleur vitrine enregistrer      # Cassandra et Redis locaux démarrés
./aiguilleur vitrine construire       # site/dist : index.html, app.js, donnees.js, style.css, polices, icône
python -m http.server 8610 --directory site/dist      # essai local
```

`site/dist` ne contient que des fichiers statiques, sans étape de construction côté hébergeur : n'importe quel hébergement de fichiers convient. Le projet Vercel `aiguilleur` existe déjà ; `.vercel/project.json` (non versionné) le désigne, ou bien `VERCEL_ORG_ID` et `VERCEL_PROJECT_ID`.

```bash
scripts/publier_site.sh              # npx vercel deploy site/dist --prod, avec le compte de « vercel login »
scripts/verifier_site.sh             # code HTTP de chaque fichier, absence de clé et d'adresse
```

Le script de la page n'a aucune dépendance et ne fait aucun appel réseau. Les graphes sont dessinés en SVG à partir des données. Les polices Overpass et Overpass Mono (licence OFL, `site/dist/polices/LICENCE-OFL.txt`) sont servies avec le site.

## 2. L'application en direct (comptes à ouvrir)

Pour que les visiteurs envoient eux-mêmes des requêtes, il faut l'interface Streamlit et deux bases hébergées. Les trois services ont une offre gratuite et demandent chacun un compte personnel :

| Rôle | Service (offre gratuite) | Ce qu'il faut y faire |
|---|---|---|
| Cassandra | Astra DB (DataStax) | créer une base et le keyspace `aiguilleur` dans la console, télécharger le Secure Connect Bundle, créer un jeton d'application |
| Redis | Redis Cloud (30 Mo) ou Upstash | créer une base, noter l'hôte, le port et le mot de passe ; TLS activé |
| Interface | Streamlit Community Cloud | relier un dépôt GitHub qui contient le projet, désigner `interface/app.py`, coller les secrets |

Streamlit Community Cloud déploie depuis un dépôt GitHub. Ce dépôt n'existe pas encore. Il reste à décider s'il sera public ou privé, et ce qu'il contiendra (pas `PLAN.md`).

### Tout passe par des variables d'environnement

Le code lit sa configuration dans l'environnement (`src/aiguilleur/config.py`). Sur Streamlit Community Cloud, les secrets de l'application tiennent ce rôle. `interface/app.py` recopie dans l'environnement toutes les clés `AIGUILLEUR_*` qu'il y trouve. Le modèle est `.streamlit/secrets.toml.exemple` :

| Variable | Valeur |
|---|---|
| `AIGUILLEUR_ASTRA_BUNDLE_BASE64` | le bundle encodé (`base64 -w0 secure-connect-….zip`) ; le code l'écrit dans un fichier temporaire lisible du seul processus |
| `AIGUILLEUR_ASTRA_BUNDLE` | ou bien le chemin du bundle, sur une machine où l'on peut déposer un fichier |
| `AIGUILLEUR_ASTRA_JETON` | le jeton d'application Astra (`AstraCS:…`) |
| `AIGUILLEUR_KEYSPACE` | `aiguilleur` |
| `AIGUILLEUR_COHERENCE` | `LOCAL_QUORUM` (trois répliques chez Astra) |
| `AIGUILLEUR_REDIS_HOTE`, `_PORT`, `_MOT_DE_PASSE` | ceux de la base Redis hébergée |
| `AIGUILLEUR_REDIS_TLS` | `oui` |

Ni le bundle, ni le jeton, ni le mot de passe ne vont dans un fichier du projet. `.gitignore` exclut `.env`, `secure-connect-*.zip`, `.streamlit/secrets.toml` et `.vercel/`.

### Ce qui change avec Astra DB

- Astra refuse `CREATE KEYSPACE` en CQL. Quand un bundle est configuré, `schema.creer` saute le fichier `01_keyspace.cql` et utilise le keyspace créé dans la console.
- Astra réplique trois fois dans une région. `LOCAL_QUORUM` y garde le sens que `LOCAL_ONE` avait sur un seul nœud : une lecture voit la dernière écriture confirmée.
- L'index secondaire de `04_index.cql` est un index classique. Astra n'accepte que les index SAI. Si la création échoue, il faut le remplacer par `CREATE CUSTOM INDEX … USING 'StorageAttachedIndex'`. Je n'ai pas pu vérifier ce point sans compte.
- Les latences mesurées en local (moins de 10 ms par appel au 95e centile) ne tiendront pas : chaque aller-retour vers une base hébergée coûte quelques millisecondes de réseau.

### Ordre des opérations, une fois les comptes ouverts

1. Astra : créer la base, puis le keyspace `aiguilleur`, puis le jeton. Télécharger le bundle.
2. Redis Cloud : créer la base. Noter l'hôte, le port et le mot de passe.
3. En local, avec ces variables dans `.env` : `./aiguilleur schema creer`, `./aiguilleur donnees generer --taille petit`, `./aiguilleur donnees charger --taille petit`, puis `./aiguilleur redis initialiser`. Le petit jeu de données tient dans les 30 Mo de Redis Cloud.
4. Streamlit Community Cloud : nouvelle application sur le dépôt, fichier `interface/app.py`, secrets collés depuis le modèle.
5. Restreindre l'accès dans les réglages de l'application (visiteurs invités) si l'on ne veut pas que n'importe qui lance du trafic ou des arrêts simulés sur les bases.
