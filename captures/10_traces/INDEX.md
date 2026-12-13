# Captures

| N° | Date | Titre | Commande | Durée | Code | Fichiers |
|---|---|---|---|---|---|---|
| 001 | 13/12/2026 15:39:52 | Schéma : ajout des deux tables de traces (06_traces.cql) | `./aiguilleur schema creer` | 0,69 s | 0 | 001_schema-ajout-des-deux-tables-de-traces-06-traces-c.png |
| 002 | 13/12/2026 15:40:13 | Agent de démonstration : une exécution et l'arbre de sa trace | `./aiguilleur agent --graine 4` | 1,55 s | 0 | 002_agent-de-demonstration-une-execution-et-l-arbre-de.png |
| 003 | 13/12/2026 15:40:27 | Agent de démonstration : dix exécutions | `./aiguilleur agent --executions 10 --graine 100 --bilan` | 6,54 s | 0 | 003_agent-de-demonstration-dix-executions.png |
| 004 | 13/12/2026 15:40:38 | Outils du jour : palmarès Redis et derniers appels dans Cassandra | `./aiguilleur outils --outil lire_compte` | 0,40 s | 0 | 004_outils-du-jour-palmares-redis-et-derniers-appels-d.png |
| 005 | 13/12/2026 15:44:46 | Traces dans les deux bases : partition Cassandra, classement et spans en cours dans Redis | `(session libre)` | 16,78 s | 0 | 005_traces-dans-les-deux-bases-partition-cassandra-cla_p1.png, 005_traces-dans-les-deux-bases-partition-cassandra-cla_p2.png |
| 008 | 13/12/2026 17:33:39 | Traces d'agents : arbre et chronologie d'une exécution | navigateur : `http://127.0.0.1:8501/traces` | — | — | 008_traces-d-agents-arbre-et-chronologie-d-une-executi.png |
| 007 | 13/12/2026 17:33:11 | Interface : capture de l'écran des traces dans Chrome | `node outils/capture_web.mjs --scenario scripts/sessions/traces.json --groupe 10_traces` | 28,42 s | 0 | 007_interface-capture-de-l-ecran-des-traces-dans-chrom.png |
| 006 | 13/12/2026 17:32:38 | Interface : serveur Streamlit pour l'écran des traces | `./aiguilleur interface --sans-navigateur` | 69,33 s | 0 | 006_interface-serveur-streamlit-pour-l-ecran-des-trace.png |
