# Captures

| N° | Date | Titre | Commande | Durée | Code | Fichiers |
|---|---|---|---|---|---|---|
| 001 | 13/12/2026 18:53:31 | Mise en ligne : publication du site statique dans le projet Vercel aiguilleur | `scripts/publier_site.sh` | 6,50 s | 0 | 001_mise-en-ligne-publication-du-site-statique-dans-le.png |
| 002 | 13/12/2026 18:53:38 | Mise en ligne : codes HTTP du site publié et contrôle du contenu | `scripts/verifier_site.sh https://aiguilleur-indol.vercel.app` | 2,96 s | 0 | 002_mise-en-ligne-codes-http-du-site-publie-et-control.png |
| 004 | 13/12/2026 18:53:48 | Site : vue d'ensemble, architecture et appel rejoué sur le panneau | navigateur : `https://aiguilleur-indol.vercel.app/?accueil#accueil` | — | — | 004_site-vue-d-ensemble-architecture-et-appel-rejoue-s.png |
| 005 | 13/12/2026 18:53:55 | Site : console, appel servi par un fournisseur | navigateur : `https://aiguilleur-indol.vercel.app/?console#console` | — | — | 005_site-console-appel-servi-par-un-fournisseur.png |
| 006 | 13/12/2026 18:54:01 | Site : console, la même requête servie par le cache | navigateur : `https://aiguilleur-indol.vercel.app/?console#console` | — | — | 006_site-console-la-meme-requete-servie-par-le-cache.png |
| 007 | 13/12/2026 18:54:07 | Site : console, repli pendant une panne du fournisseur | navigateur : `https://aiguilleur-indol.vercel.app/?console#console` | — | — | 007_site-console-repli-pendant-une-panne-du-fournisseu.png |
| 008 | 13/12/2026 18:54:14 | Site : laboratoire, arrêt après l'intention et appels simultanés | navigateur : `https://aiguilleur-indol.vercel.app/?laboratoire#laboratoire` | — | — | 008_site-laboratoire-arret-apres-l-intention-et-appels.png |
| 009 | 13/12/2026 18:54:45 | Site : trafic rejoué, panne d'un fournisseur en cours de route | navigateur : `https://aiguilleur-indol.vercel.app/?trafic#trafic` | — | — | 009_site-trafic-rejoue-panne-d-un-fournisseur-en-cours.png |
| 010 | 13/12/2026 18:54:50 | Site : historique et coûts | navigateur : `https://aiguilleur-indol.vercel.app/?historique#historique` | — | — | 010_site-historique-et-couts.png |
| 011 | 13/12/2026 18:54:55 | Site : catalogue et classements | navigateur : `https://aiguilleur-indol.vercel.app/?catalogue#catalogue` | — | — | 011_site-catalogue-et-classements.png |
| 012 | 13/12/2026 18:55:00 | Site : traces d'agents | navigateur : `https://aiguilleur-indol.vercel.app/?traces#traces` | — | — | 012_site-traces-d-agents.png |
| 013 | 13/12/2026 18:55:06 | Site : essais de charge | navigateur : `https://aiguilleur-indol.vercel.app/?charge#charge` | — | — | 013_site-essais-de-charge.png |
| 003 | 13/12/2026 18:53:41 | Mise en ligne : parcours des écrans du site publié | `node outils/capture_web.mjs --url https://aiguilleur-indol.vercel.app --scenario scripts/sessions/site.json --groupe 15_mise_en_ligne` | 84,79 s | 0 | 003_mise-en-ligne-parcours-des-ecrans-du-site-publie.png |
| 015 | 13/12/2026 18:55:13 | Site à la largeur d'un téléphone : vue d'ensemble | navigateur : `https://aiguilleur-indol.vercel.app/?accueil#accueil` | — | — | 015_site-a-la-largeur-d-un-telephone-vue-d-ensemble.png |
| 016 | 13/12/2026 18:55:20 | Site à la largeur d'un téléphone : console | navigateur : `https://aiguilleur-indol.vercel.app/?console#console` | — | — | 016_site-a-la-largeur-d-un-telephone-console.png |
| 014 | 13/12/2026 18:55:06 | Mise en ligne : le site publié à la largeur d'un téléphone | `node outils/capture_web.mjs --url https://aiguilleur-indol.vercel.app --scenario scripts/sessions/site_telephone.json --groupe 15_mise_en_ligne --largeur 390 --hauteur 844 --echelle 2` | 14,30 s | 0 | 014_mise-en-ligne-le-site-publie-a-la-largeur-d-un-tel.png |
