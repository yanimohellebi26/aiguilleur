# outils/

- `capture` : exécute une commande dans un pseudo-terminal et enregistre ce qu'elle affiche, en PNG
  (rendu du terminal GNOME d'Ubuntu) et en texte. Les images vont dans `captures/<groupe>/`, numérotées,
  avec un `INDEX.md` par dossier.

  ```bash
  outils/capture -g 04_scenarios "Scénario S1" -- ./aiguilleur scenario S1
  outils/capture -g 02_cassandra --saisie scripts/sessions/requetes.cql --depuis "Connected to" "cqlsh" -- cqlsh
  ```

  `--saisie` tape les lignes d'un fichier à l'invite du programme (cqlsh, redis-cli) ; `--depuis`
  recadre l'image à partir d'une ligne ; `--colonnes` et `--lignes` règlent la taille du terminal
  (100 × 50 par défaut). `outils/capture --help` donne le reste.

- `capture_web.mjs` : captures de l'interface Streamlit. Lance Chrome sans fenêtre, joue un scénario
  JSON (aller sur une page, cliquer, saisir, attendre) et enregistre chaque page entière en PNG, avec la
  même numérotation et le même `INDEX.md` que `capture`. Node 22 suffit (WebSocket intégré), rien à
  installer. Le serveur doit déjà tourner (`./aiguilleur interface`).

  ```bash
  node outils/capture_web.mjs --scenario scripts/sessions/interface.json --groupe 08_interface
  ```

- `notebooks.py` : construit les notebooks depuis `notebooks/sources/*.py` et les exécute.
- `voir_notebook.py` : affiche dans le terminal les sorties d'un notebook exécuté.

L'outil a son propre environnement (`outils/.venv`, avec `pyte` et `Pillow`).
