# Captures

| N° | Date | Titre | Commande | Durée | Code | Fichiers |
|---|---|---|---|---|---|---|
| 003 | 12/12/2026 22:48:56 | Console : appel servi par un fournisseur | navigateur : `http://127.0.0.1:8599/` | — | — | 003_console-appel-servi-par-un-fournisseur.png |
| 004 | 12/12/2026 22:48:59 | Console : la même requête servie par le cache | navigateur : `http://127.0.0.1:8599/` | — | — | 004_console-la-meme-requete-servie-par-le-cache.png |
| 005 | 12/12/2026 22:49:12 | Trafic en direct : panne d'aquilon pendant le trafic | navigateur : `http://127.0.0.1:8599/trafic` | — | — | 005_trafic-en-direct-panne-d-aquilon-pendant-le-trafic.png |
| 006 | 12/12/2026 22:49:15 | Historique : appels d'une application | navigateur : `http://127.0.0.1:8599/historique` | — | — | 006_historique-appels-d-une-application.png |
| 007 | 12/12/2026 22:49:17 | Historique : erreurs d'un modèle | navigateur : `http://127.0.0.1:8599/historique` | — | — | 007_historique-erreurs-d-un-modele.png |
| 008 | 12/12/2026 22:49:20 | Historique : coûts d'une équipe sur le mois | navigateur : `http://127.0.0.1:8599/historique` | — | — | 008_historique-couts-d-une-equipe-sur-le-mois.png |
| 009 | 12/12/2026 22:49:22 | Catalogue : recherche multicritère | navigateur : `http://127.0.0.1:8599/catalogue` | — | — | 009_catalogue-recherche-multicritere.png |
| 010 | 12/12/2026 22:49:25 | Catalogue : classements sur sept jours | navigateur : `http://127.0.0.1:8599/catalogue` | — | — | 010_catalogue-classements-sur-sept-jours.png |
| 011 | 12/12/2026 22:49:32 | Laboratoire : arrêt après l'intention puis réconciliation | navigateur : `http://127.0.0.1:8599/laboratoire` | — | — | 011_laboratoire-arret-apres-l-intention-puis-reconcili.png |
| 012 | 12/12/2026 22:49:36 | Laboratoire : appels simultanés sur un budget | navigateur : `http://127.0.0.1:8599/laboratoire` | — | — | 012_laboratoire-appels-simultanes-sur-un-budget.png |
| 002 | 12/12/2026 22:48:49 | Interface : captures des cinq écrans dans Chrome | `node outils/capture_web.mjs --url http://127.0.0.1:8599 --scenario scripts/sessions/interface.json --groupe 08_interface` | 46,75 s | 0 | 002_interface-captures-des-cinq-ecrans-dans-chrome.png |
| 001 | 12/12/2026 22:48:49 | Interface : démarrage du serveur Streamlit | `timeout -s INT 600 ./aiguilleur interface --port 8599 --sans-navigateur` | 48,00 s | 0 | 001_interface-demarrage-du-serveur-streamlit.png |
