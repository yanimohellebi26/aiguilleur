# Captures

| N° | Date | Titre | Commande | Durée | Code | Fichiers |
|---|---|---|---|---|---|---|
         echo "$e : $(node outils/console_chrome.mjs '"'"'http://127.0.0.1:8610/?'"'"'$e'"'"'#'"'"'$e \| wc -l) message(s)"; done'` | 52,45 s | 0 | 004_site-aucune-erreur-dans-la-console-de-chrome-ecran.png |
| 001 | 13/12/2026 18:49:50 | Site de relecture : enregistrement d'une exécution locale sur un banc à part | `./aiguilleur vitrine enregistrer` | 55,26 s | 0 | 001_site-de-relecture-enregistrement-d-une-execution-l.png |
| 002 | 13/12/2026 18:50:45 | Site de relecture : construction des pages statiques | `./aiguilleur vitrine construire` | 0,23 s | 0 | 002_site-de-relecture-construction-des-pages-statiques.png |
| 004 | 13/12/2026 18:50:46 | Site : aucune erreur dans la console de Chrome, écran par écran | `bash -c 'for e in accueil console laboratoire trafic historique catalogue traces charge; do
             echo "$e : $(node outils/console_chrome.mjs '"'"'http://127.0.0.1:8610/?'"'"'$e'"'"'#'"'"'$e \| wc -l) message(s)"; done'` | 52,58 s | 0 | 004_site-aucune-erreur-dans-la-console-de-chrome-ecran.png |
| 006 | 13/12/2026 18:51:46 | Site : vue d'ensemble, architecture et appel rejoué sur le panneau | navigateur : `http://127.0.0.1:8610/?accueil#accueil` | — | — | 006_site-vue-d-ensemble-architecture-et-appel-rejoue-s.png |
| 007 | 13/12/2026 18:51:53 | Site : console, appel servi par un fournisseur | navigateur : `http://127.0.0.1:8610/?console#console` | — | — | 007_site-console-appel-servi-par-un-fournisseur.png |
| 008 | 13/12/2026 18:51:59 | Site : console, la même requête servie par le cache | navigateur : `http://127.0.0.1:8610/?console#console` | — | — | 008_site-console-la-meme-requete-servie-par-le-cache.png |
| 009 | 13/12/2026 18:52:05 | Site : console, repli pendant une panne du fournisseur | navigateur : `http://127.0.0.1:8610/?console#console` | — | — | 009_site-console-repli-pendant-une-panne-du-fournisseu.png |
| 010 | 13/12/2026 18:52:12 | Site : laboratoire, arrêt après l'intention et appels simultanés | navigateur : `http://127.0.0.1:8610/?laboratoire#laboratoire` | — | — | 010_site-laboratoire-arret-apres-l-intention-et-appels.png |
| 011 | 13/12/2026 18:52:43 | Site : trafic rejoué, panne d'un fournisseur en cours de route | navigateur : `http://127.0.0.1:8610/?trafic#trafic` | — | — | 011_site-trafic-rejoue-panne-d-un-fournisseur-en-cours.png |
| 012 | 13/12/2026 18:52:48 | Site : historique et coûts | navigateur : `http://127.0.0.1:8610/?historique#historique` | — | — | 012_site-historique-et-couts.png |
| 013 | 13/12/2026 18:52:53 | Site : catalogue et classements | navigateur : `http://127.0.0.1:8610/?catalogue#catalogue` | — | — | 013_site-catalogue-et-classements.png |
| 014 | 13/12/2026 18:52:58 | Site : traces d'agents | navigateur : `http://127.0.0.1:8610/?traces#traces` | — | — | 014_site-traces-d-agents.png |
| 015 | 13/12/2026 18:53:03 | Site : essais de charge | navigateur : `http://127.0.0.1:8610/?charge#charge` | — | — | 015_site-essais-de-charge.png |
| 005 | 13/12/2026 18:51:39 | Site : parcours des écrans servis en local | `node outils/capture_web.mjs --url http://127.0.0.1:8610 --scenario scripts/sessions/site.json --groupe 14_site` | 84,03 s | 0 | 005_site-parcours-des-ecrans-servis-en-local.png |
| 017 | 13/12/2026 18:53:10 | Site à la largeur d'un téléphone : vue d'ensemble | navigateur : `http://127.0.0.1:8610/?accueil#accueil` | — | — | 017_site-a-la-largeur-d-un-telephone-vue-d-ensemble.png |
| 018 | 13/12/2026 18:53:17 | Site à la largeur d'un téléphone : console | navigateur : `http://127.0.0.1:8610/?console#console` | — | — | 018_site-a-la-largeur-d-un-telephone-console.png |
| 016 | 13/12/2026 18:53:04 | Site : parcours à la largeur d'un téléphone, en local | `node outils/capture_web.mjs --url http://127.0.0.1:8610 --scenario scripts/sessions/site_telephone.json --groupe 14_site --largeur 390 --hauteur 844 --echelle 2` | 13,71 s | 0 | 016_site-parcours-a-la-largeur-d-un-telephone-en-local.png |
| 003 | 13/12/2026 18:50:46 | Site : serveur local des pages construites | `timeout -s INT 900 .venv/bin/python -m http.server 8610 --bind 127.0.0.1 --directory site/dist` | 151,54 s | 0 | 003_site-serveur-local-des-pages-construites_p1.png, 003_site-serveur-local-des-pages-construites_p2.png, 003_site-serveur-local-des-pages-construites_p3.png |
