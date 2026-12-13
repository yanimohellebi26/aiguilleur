# %% [markdown]
# # 4. Expériences : mesurer ce que les choix de modélisation apportent et coûtent
#
# Les notebooks précédents montrent *que* les requêtes fonctionnent. Celui-ci mesure *combien*
# coûtent les choix faits, et vérifie par l'expérience ce que le cours annonce : apport d'un cache,
# effet des expirations, intérêt des index tenus par l'application, comportement sous concurrence,
# atomicité des transactions, cohérence entre les deux bases, impact de la modélisation Cassandra.
#
# | n° | Sujet | Question | Bases |
# |---|---|---|---|
# | E1 | cache | Que gagne-t-on à lire dans Redis plutôt que dans Cassandra, et à resservir une réponse ? | les deux |
# | E2 | expiration | Fenêtre fixe ou glissante ? Une durée de vie borne-t-elle la mémoire ? Quelle précision ? | les deux |
# | E3 | index multicritères | Que rapportent les index Redis à la lecture, que coûtent-ils à l'écriture ? | Redis |
# | E4 | concurrence, transactions | Comment réserver un budget sans le dépasser ? Que garantit MULTI … EXEC ? | Redis |
# | E5 | cohérence entre bases | Que reste-t-il après un arrêt entre deux écritures ? Combien de temps une copie reste-t-elle fausse ? | les deux |
# | E6 | modélisation | Que vaut une table dédiée face à un index, à ALLOW FILTERING, à un filtrage applicatif ? | Cassandra |
#
# ## Méthode
#
# - **Mesures répétées.** Une durée isolée ne dit rien. Chaque durée est la médiane d'au moins
#   30 répétitions (souvent 60 ou 200), donnée avec le 95e centile ; les premières exécutions
#   (connexions, requêtes préparées, caches du système) sont écartées. Quand une expérience compte
#   des événements plutôt que des durées, le nombre de répétitions est indiqué dans son protocole.
# - **Banc d'essai à part.** Les expériences ne touchent ni au keyspace `aiguilleur` ni à la base
#   Redis 0 : elles créent leurs keyspaces (`aiguilleur_exp_…`), travaillent dans la base Redis 14 sous
#   le préfixe `exp`, et suppriment tout à la fin. Les jeux de données sont générés avec une graine
#   fixe : les volumes sont identiques d'une exécution à l'autre, seules les durées varient.
# - **Résultats conservés.** Chaque expérience écrit ses tableaux dans `resultats/*.csv` et ses
#   figures dans `resultats/figures/`. Les figures suivent une même convention : un seul axe des
#   ordonnées, échelle logarithmique annoncée dans le sous-titre quand elle est utilisée.
# - **Reproduire.** `./aiguilleur experience E3` relance une expérience, `./aiguilleur experience toutes`
#   les relance toutes (cinq minutes environ). Le code est dans `src/aiguilleur/experiences/`, un module
#   par expérience ; la question, le protocole et les limites y sont écrits en tête de fichier.
#
# ## Ce que ces mesures ne disent pas
#
# Tout tourne sur une seule machine : le client Python, Redis (conteneur Docker) et Cassandra
# (un nœud, facteur de réplication 1). Trois conséquences à garder en tête en lisant les chiffres :
#
# 1. un aller-retour ne coûte que quelques dizaines de microsecondes ; sur un réseau réel, tout ce
#    qui multiplie les allers-retours serait pénalisé bien davantage ;
# 2. une requête Cassandra qui devrait interroger tous les nœuds d'une grappe ne coûte ici qu'une
#    lecture locale : les écarts mesurés en E6 sont des minorants ;
# 3. le client est en Python : une partie du temps mesuré est du décodage, et les « clients
#    simultanés » de E4 sont des fils d'exécution qui ne calculent pas en parallèle.
#
# Les ordres de grandeur et les comparaisons sont fiables ; les valeurs absolues sont celles de
# cette machine.

# %%
import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd().parent / "src"))

from IPython.display import Image, display

from aiguilleur.experiences import banc, e1_cache, e2_expiration, e3_index, e4_concurrence, e5_coherence, e6_modelisation
from aiguilleur.experiences.mesures import ms


def figures(resultat: dict) -> None:
    for chemin in resultat["figures"]:
        display(Image(filename=str(chemin), width=760))


ctx = banc.ouvrir_banc("petit")
version_cassandra = ctx.db.executer("SELECT release_version FROM system.local").one().release_version
version_redis = ctx.r.info("server")["redis_version"]        # INFO : diagnostic seulement, pas un besoin métier
print(f"Machine      : {os.cpu_count()} cœurs, Python {platform.python_version()}")
print(f"Cassandra    : {version_cassandra}, un nœud, keyspace du banc « {ctx.config.keyspace} »")
print(f"Redis        : {version_redis}, base {ctx.config.redis_base}, préfixe « {ctx.config.prefixe} »")
print(f"Jeu du banc  : {ctx.bilan_du_chargement['appels_par_id']} appels, {ctx.bilan_du_chargement['modeles']} modèles, "
      f"{ctx.bilan_du_chargement['applications']} applications (taille « petit », graine 7)")

# %% [markdown]
# ## E1. Apport du cache
#
# **Question.** La passerelle lit le profil d'une clé d'API à chaque appel, et resserre les réponses
# déjà connues. Que gagne-t-on à passer par Redis, et de quoi ce gain dépend-il ?
#
# **Protocole.**
# (a) Le profil d'une clé et la fiche d'un modèle sont lus 200 fois par chacun des chemins
# possibles : Redis seul ; Cassandra seul ; échec du cache (lecture Redis infructueuse, lecture
# Cassandra, écriture dans Redis), le profil étant supprimé avant chaque mesure, hors chronomètre.
# (b) 300 appels traversent la passerelle complète. Une part réglable d'entre eux répète l'une de
# dix questions fréquentes ; les autres sont uniques. Tous sont à température 0, donc éligibles au
# cache de réponses.

# %%
r1 = e1_cache.executer(ctx)

# %%
figures(r1)

# %%
redis_, cassandra, echec = (l["mediane_ms"] for l in r1["lectures"][:3])
seuil = (echec - cassandra) / (echec - redis_)
print(f"Lecture du profil : Redis {ms(redis_)}, Cassandra {ms(cassandra)}, échec du cache {ms(echec)}.")
print(f"Le cache est rentable dès que {seuil * 100:.0f} % des lectures le trouvent rempli :")
print(f"  taux × {ms(redis_)} + (1 − taux) × {ms(echec)} < {ms(cassandra)}  ⇔  taux > {seuil * 100:.0f} %")
premier, dernier = r1["reponses"][0], r1["reponses"][-1]
print(f"Cache de réponses : {premier['cout_facture_eur']:.4f} € sans répétition, {dernier['cout_facture_eur']:.4f} € quand "
      f"{dernier['taux_de_cache_pct']:.0f} % des appels viennent du cache.".replace(".", ",", 2))

# %% [markdown]
# **Analyse.**
#
# - *Lecture de référence.* Le profil se lit environ dix fois plus vite dans Redis (un
#   `HGETALL`) que dans Cassandra (deux `SELECT` par clé primaire : la clé, puis l'application).
#   Un échec du cache coûte plus cher qu'une lecture directe de Cassandra : il paie la lecture
#   infructueuse, les deux `SELECT` et l'écriture du cache. Le cache n'est donc rentable qu'au-delà
#   d'un certain taux de succès, calculé ci-dessus : entre un tiers et la moitié selon les
#   exécutions. Avec une durée de vie de 300 s, une application qui appelle plus d'une fois toutes
#   les cinq minutes est très au-dessus.
# - *Il faut relativiser ce gain.* On gagne un peu plus d'une demi-milliseconde sur un appel dont
#   le modèle met plusieurs centaines de millisecondes à répondre. La vraie raison de mettre le
#   profil dans Redis n'est pas cette latence : c'est que les contrôles d'un appel refusé ne
#   touchent jamais Cassandra, et que Cassandra n'a pas à servir deux lectures par appel pour une
#   donnée qui change quelques fois par mois.
# - *Cache de réponses.* Le coût facturé baisse en proportion directe de la part d'appels
#   servis par le cache. Le taux de cache reste un peu sous la part de questions répétées : chacune
#   des dix questions fréquentes doit être posée une première fois. Un appel servi par le cache
#   passe encore près de 2 ms dans la passerelle : il est consigné dans Cassandra comme les autres
#   (statut `cache`) et compte dans le quota.
#
# **Limites.** Le cache de réponses ne reconnaît que la requête identique (même modèle, même
# texte, mêmes paramètres, température 0) : deux formulations d'une même question sont deux
# entrées. Les questions répétées sont tirées uniformément parmi dix, ce qui est plus favorable
# qu'un trafic réel. Les coûts et les durées des modèles sont simulés ; seul le temps passé dans la
# passerelle et les bases est mesuré.

# %% [markdown]
# ## E2. Expiration
#
# **Questions.** (a) Le quota par fenêtre fixe laisse-t-il passer plus d'appels que prévu autour
# d'un changement de fenêtre, et que coûte la fenêtre glissante ? (b) Une durée de vie borne-t-elle
# le nombre de clés présentes sous un flux constant d'écritures ? (c) Avec quelle précision une
# donnée expire-t-elle, dans Redis et dans Cassandra ?
#
# **Protocole.**
# (a) Quota de 20 appels par fenêtre de 2 s. Vingt appels partent dans les 0,3 s qui précèdent un
# changement de fenêtre, vingt autres juste après ; chaque appel est présenté aux deux stratégies.
# Cinq répétitions (le résultat est un comptage, pas une durée). Le coût d'un contrôle est mesuré
# 300 fois pour chaque stratégie.
# (b) Trois écrivains ajoutent 25 clés par seconde pendant 8 s : sans durée de vie, avec 4 s, avec
# 2 s. Les clés présentes sont comptées toutes les 0,25 s par `EXISTS` sur les clés écrites.
# (c) `SET … EX` de 1, 2 et 3 s dans Redis ; `INSERT … USING TTL` de 2 et 3 s dans Cassandra, écrits
# à des instants quelconques de la seconde ; trente essais par durée.

# %%
r2 = e2_expiration.executer(ctx)

# %%
figures(r2)

# %% [markdown]
# **Analyse.**
#
# - *Fenêtre fixe.* Elle accepte 40 appels en 0,6 s pour un quota de 20 par 2 s : le compteur
#   repart de zéro au changement de fenêtre. C'est le défaut connu de cette stratégie, mais il est
#   borné : jamais plus de deux fois le quota sur un intervalle de la durée d'une fenêtre. La
#   fenêtre glissante (un ZSET d'instants, purgé par `ZREMRANGEBYSCORE`) refuse les vingt appels de
#   la seconde rafale : elle respecte le quota sur tout intervalle.
# - *Leur coût en temps est le même* (une transaction, un aller-retour). Leur coût en mémoire ne
#   l'est pas : un entier par clé d'API pour la fenêtre fixe, un membre de ZSET par appel de la
#   fenêtre pour la glissante. Je garde la fenêtre fixe pour le quota par minute (c'est une
#   protection, un dépassement borné y est acceptable) ; la variante glissante existe dans le code
#   si l'exactitude devenait nécessaire.
# - *Durée de vie et mémoire.* Sans durée de vie, le nombre de clés croît tant que l'on écrit et ne
#   redescend jamais. Avec une durée de vie, il plafonne à débit × durée de vie (100 clés pour
#   4 s, 50 pour 2 s), puis retombe à zéro sans code de nettoyage. On peut donc calculer la taille
#   maximale d'un cache avant de le mettre en place.
# - *Précision.* Redis expire à la milliseconde. Cassandra compte en secondes entières : la
#   donnée disparaît au changement de seconde, donc entre TTL − 1 s et TTL après l'écriture.
#   Conséquence pour le modèle : les échéances courtes (clé inconnue retenue 30 s, fenêtres de
#   quota, verrous, suspension d'un fournisseur) sont dans Redis ; Cassandra ne porte que des durées
#   longues (intention d'appel : 24 h ; texte des prompts : 7 jours), pour lesquelles une seconde
#   ne compte pas.
#
# **Limites.** Les instants sont mesurés côté client : ils incluent l'aller-retour et le pas de
# relevé (2 ms pour Redis, 20 ms pour Cassandra). L'essai (a) est calé sur le changement de
# fenêtre, c'est-à-dire sur le cas le plus défavorable à la fenêtre fixe ; un trafic régulier ne le
# rencontre pas. Une donnée expirée dans Cassandra n'est pas « gratuite » pour autant : elle
# devient un marqueur de suppression que la compaction devra éliminer, ce que cette mesure ne voit
# pas.

# %% [markdown]
# ## E3. Index multicritères
#
# **Question.** Le catalogue est un ensemble de fiches (HASH). Pour retrouver des modèles par leurs
# propriétés, l'application tient elle-même des index (SET et ZSET). Combien cela fait-il gagner à
# la lecture, combien cela coûte-t-il à l'écriture, et à partir de quelle taille est-ce utile ?
#
# **Protocole.** Quatre catalogues synthétiques de 24, 100, 1 000 et 10 000 modèles sont écrits
# sous un préfixe de clés à part, par la fonction du projet.
# Besoin A, *« les dix modèles actifs les moins chers sachant coder »*, de quatre façons : sans
# index en lisant les fiches une par une ; sans index en les lisant dans une seule transaction ;
# par intersection d'index (`ZINTERSTORE`) ; par l'index combiné (un `ZRANGE`).
# Besoin B, *« actifs, sachant coder et raisonner, contexte ≥ 32 000, prix ≤ 4 €, les dix meilleurs
# en qualité »* : sans index, puis par intersection (l'index combiné ne sait pas répondre).
# 60 mesures par cas ; les réponses sont comparées entre elles. Côté écriture : 200 mises à jour
# d'un modèle avec ses index, contre 200 écritures d'une fiche seule.

# %%
r3 = e3_index.executer(ctx)

# %%
figures(r3)

# %% [markdown]
# **Analyse.**
#
# - *Sans index, le coût est proportionnel au catalogue* : il faut lire toutes les fiches pour en
#   garder dix. Fiche par fiche, c'est un aller-retour par modèle ; dans une seule transaction, on
#   économise les allers-retours mais on transfère et décode toujours tout le catalogue, et la
#   transaction occupe Redis pendant toute sa durée.
# - *L'intersection d'index* ne lit aucune fiche. Son coût croît avec la taille des ensembles
#   intersectés, pas avec celle du catalogue : il reste de l'ordre de la milliseconde à 10 000
#   modèles. Le besoin B coûte plus cher que le A : chaque critère de plage est d'abord matérialisé
#   par `ZRANGESTORE` dans un ZSET temporaire, et cette copie est proportionnelle au nombre de
#   modèles dans la plage.
# - *L'index combiné* (modèles actifs d'une tâche, triés par prix) répond en temps constant,
#   quelle que soit la taille : un seul `ZRANGE`. Mais il ne répond qu'à une question, celle
#   pour laquelle il a été construit. C'est le même compromis que dans Cassandra : une structure
#   par requête fréquente, et une solution générale plus lente pour le reste.
# - *À la taille réelle du projet (24 modèles), le gain absolu est d'une demi-milliseconde* face à
#   la lecture de toutes les fiches en une transaction. Les index ne se justifient donc pas par la
#   mesure à cette taille, mais par trois raisons : la
#   recherche du modèle le moins cher est sur le chemin de chaque appel qui ne nomme pas son
#   modèle ; elle tient en un aller-retour ; et elle ne se dégrade pas si le catalogue grossit.
# - *Le prix.* Mettre à jour un modèle avec ses index coûte environ quatre fois une écriture de
#   fiche (une vingtaine de commandes sous `WATCH`), et chaque modèle occupe une dizaine d'entrées
#   d'index en plus de sa fiche. Le catalogue change quelques fois par mois et se lit à chaque
#   appel : le compromis est du bon côté. Le risque est plutôt l'écart entre
#   une fiche et ses index si une écriture contourne la fonction `projeter` (montré au notebook 2,
#   § 8), d'où le chemin d'écriture unique et la reconstruction possible à partir de Cassandra.
#
# **Limites.** Client et serveur partagent la machine : sur un réseau où l'aller-retour coûterait
# 0,5 ms, la lecture fiche par fiche de 10 000 modèles prendrait cinq secondes, et l'écart serait
# bien plus grand. Les catalogues synthétiques ont des propriétés tirées uniformément, sans les
# corrélations d'un vrai catalogue (les modèles chers sont aussi les plus capables).

# %% [markdown]
# ## E4. Concurrence et transactions
#
# **Questions.** (a) Plusieurs appels simultanés réservent une part du budget d'une même équipe.
# « Lire le montant engagé, vérifier le plafond, incrémenter » tient en trois temps : que se
# passe-t-il quand d'autres clients s'intercalent, et que coûte chaque protection ? (b) Le solde
# d'un appel modifie plusieurs clés ; que reste-t-il si le client s'arrête au milieu ?
#
# **Protocole.**
# (a) Le budget permet exactement 100 réservations. De 1 à 32 clients simultanés réservent en
# boucle jusqu'au premier refus, de quatre façons : sans protection ; `WATCH / MULTI / EXEC`
# (la fonction du projet) ; verrou `SET NX EX` ; « incrémenter puis corriger » (`HINCRBY`, puis
# `HINCRBY` du montant opposé si le plafond est dépassé). 30 courses par cas. Une variante mélange
# les montants (huit clients réservent 7 unités, huit une seule).
# (b) 200 soldes (19 commandes chacun) sont interrompus après un nombre de commandes tiré au
# hasard : envoyées une à une dans un cas ; mises en file après `MULTI` dans l'autre, la connexion
# étant coupée avant `EXEC`. On applique ensuite la règle de reprise du projet : rejouer le solde
# de tout appel dont le marqueur est encore présent.

# %%
r4 = e4_concurrence.executer(ctx)

# %%
figures(r4)

# %% [markdown]
# **Analyse.**
#
# - *Sans protection, le plafond est franchi dès deux clients*, dans une partie des courses ; à 32
#   clients il l'est toujours, et de jusqu'à une vingtaine de réservations sur 100. Chaque client
#   peut passer une fois le contrôle sur une valeur périmée : le dépassement est borné par le nombre
#   de clients moins un. Le débit, lui, ne montre rien de cette erreur : la version fausse est rapide.
# - *`WATCH / MULTI / EXEC` ne dépasse jamais.* Son coût est le rejeu : chaque réservation
#   acceptée invalide les transactions des autres clients, qui recommencent. À 32 clients sur la
#   même clé, on compte une dizaine de transactions abandonnées par réservation et le débit est
#   divisé par six à huit. C'est le comportement attendu d'un verrou optimiste : presque gratuit
#   quand les conflits sont rares, coûteux quand tout le monde vise la même clé.
# - *Le verrou `SET NX EX` ne dépasse jamais non plus*, mais il est plus lent dans tous les cas : il
#   ajoute une prise et une restitution à chaque opération, même sans concurrence, et les clients en
#   attente multiplient les tentatives. Il a d'autres exigences : une durée de vie (un titulaire qui
#   s'arrête bloque tout le monde jusqu'à l'expiration) et une vérification du titulaire à la
#   restitution. Le projet le réserve à ce pour quoi il est fait : interdire deux réconciliations
#   simultanées, une opération longue et rare.
# - *« Incrémenter puis corriger » est la surprise de l'expérience* : aucun dépassement, aucun
#   rejeu, et le meilleur débit des quatre, puisqu'une réservation acceptée ne coûte qu'une
#   commande. Elle repose sur l'atomicité de `HINCRBY`, qui renvoie à chaque client un montant
#   différent. Son défaut apparaît avec des montants mélangés : une grosse réservation vouée au
#   refus occupe le budget pendant un instant et fait refuser à tort une petite qui aurait tenu.
#   Dans la variante mesurée, il reste du budget inutilisé dans plus de la moitié des courses ;
#   avec `WATCH`, jamais. L'erreur est du côté prudent (on refuse trop, on ne dépense pas trop).
# - *Pourquoi le projet garde `WATCH`.* Les appels d'une même équipe se présentent rarement à la
#   même milliseconde : la contention réelle est celle des premières lignes du tableau, où `WATCH`
#   coûte peu, et sa décision est exacte. Si une équipe envoyait des dizaines d'appels simultanés,
#   la mesure dit clairement quoi faire : passer à « incrémenter puis corriger », en acceptant des
#   refus à tort près du plafond. Il faut aussi noter que la fonction du projet renonce après 200
#   tentatives (la limite a été levée pour cette mesure) : sous très forte contention, un client
#   malchanceux peut ne jamais passer.
# - *Atomicité du solde.* Envoyées une à une, les 19 commandes laissent toujours un état
#   partiel après un arrêt. Deux cas sont nuisibles : le marqueur est encore là alors que le budget
#   est déjà corrigé (la reprise corrige une seconde fois : le montant engagé final est faux) ; ou le
#   marqueur est déjà retiré alors que les compteurs ne sont pas à jour (plus rien ne signale
#   l'appel : les statistiques restent fausses). Dans `MULTI … EXEC`, un arrêt avant `EXEC` ne
#   laisse rien : la reprise rejoue le solde entier et tous les totaux sont exacts. La
#   transaction est aussi quatre à sept fois plus rapide, puisqu'elle tient en un aller-retour.
#
# **Limites.** Les clients sont des fils d'exécution d'un même processus Python : leurs commandes
# s'entrelacent bien sur le serveur, ce qui suffit à produire les courses, mais les débits sont
# ceux de ce client et non ceux de Redis. L'arrêt simulé est celui du client ; l'arrêt du
# serveur au milieu d'une transaction relève de la persistance (`./aiguilleur etude D3`). Enfin
# `MULTI … EXEC` garantit que tout part ou que rien ne part, pas qu'une commande erronée annule les autres : il
# n'y a pas de retour arrière (notebook 2, § 12).

# %% [markdown]
# ## E5. Cohérence entre les deux bases
#
# **Questions.** (a) Un appel écrit dans les deux bases, sans transaction commune. Si la
# passerelle s'arrête entre deux écritures, de combien les bases divergent-elles, l'écart est-il
# visible, et la réconciliation le referme-t-elle ? À quel prix ? (b) Le profil d'une clé est une
# copie gardée dans Redis pour une durée limitée. Si la révocation n'atteint pas Redis, combien de
# temps la clé reste-t-elle acceptée, et que coûte une durée de vie plus courte ?
#
# **Protocole.**
# (a) Pour chacun des cinq points d'arrêt du traitement, 30 appels sont interrompus à ce point. On
# relève, après l'arrêt puis après la réconciliation : les marqueurs d'appel en cours, le budget
# engagé dans Redis, la dépense consignée dans Cassandra, l'état des lignes du journal. Les
# fournisseurs simulés retiennent ce qu'ils auraient facturé : on peut ainsi comparer le coût
# retenu par la réconciliation au coût réellement dû.
# (b) Durée de vie du profil de 1, 2, 4 puis 8 s, cinq clés par durée. En régime établi, la clé
# est lue toutes les 50 ms pendant 16 s et l'on compte les lectures qui vont jusqu'à Cassandra.
# Puis la clé est révoquée dans Cassandra juste après une mise en cache, sans effacement du cache
# (le pire cas), et l'on envoie des appels jusqu'au premier refus.

# %%
r5 = e5_coherence.executer(ctx)

# %%
figures(r5)

# %% [markdown]
# **Analyse.**
#
# - *L'écart existe toujours après un arrêt, et il est toujours du même signe* : Redis a engagé
#   plus que Cassandra n'a consigné, jamais l'inverse, à cause de l'ordre choisi (réserver avant
#   de dépenser, consigner avant de solder). Et l'écart est égal au montant des réservations en
#   suspens : les trente marqueurs l'expliquent entièrement, donc la réconciliation sait quoi
#   reprendre.
# - *La réconciliation referme l'écart dans les cinq cas* (zéro marqueur, zéro écart), en moins de
#   trois millisecondes par appel. Elle décide à partir de ce que Cassandra contient : rien (la
#   réservation est libérée), une intention seule (l'issue est inconnue), une consignation
#   commencée (elle est terminée), une consignation complète (il ne manquait que le solde).
# - *Son prix est une surestimation, quand l'issue est inconnue.* Arrêt après l'intention : le
#   fournisseur n'a jamais été sollicité, mais la passerelle ne peut pas le savoir, et les trente
#   appels sont consignés « interrompu » au coût maximal réservé, alors que rien n'est dû. Arrêt
#   après la réponse du fournisseur : le coût réel est perdu avec la réponse, et l'on retient le
#   maximum, soit un tiers de trop environ. Dans les deux derniers cas, le journal contient le coût
#   réel et le compte est exact. La dépense n'est jamais sous-estimée : c'est le choix assumé
#   d'un système qui protège un budget.
# - *Clé révoquée.* Quand l'effacement du cache n'a pas lieu, la clé reste acceptée exactement
#   jusqu'à l'expiration du profil : la fenêtre mesurée est égale à la durée de vie (au pas de
#   relevé près). L'écart entre les bases est donc borné par construction, sans aucun mécanisme de
#   réparation. Le coût de cette borne se lit dans l'autre figure : diviser la durée de vie par
#   deux double les lectures Cassandra. Avec les 300 s du projet, une clé utilisée en continu
#   provoque douze relectures de son profil par heure, et une révocation mal propagée laisse au
#   pire cinq minutes d'accès. Quand la révocation est complète, aucune des clés n'est acceptée à l'appel suivant.
#
# **Limites.** Les arrêts sont des exceptions levées au point voulu : les écritures déjà envoyées
# sont acquittées, aucune n'est perdue en route, et l'on n'arrête ni Redis ni Cassandra. L'arrêt
# « pendant le journal » a lieu à un endroit fixe (après les tables de consultation, avant
# `appels_par_id`) ; les autres positions sont couvertes par le fait que chaque écriture du journal
# est une insertion par clé primaire complète, donc rejouable. La réconciliation est lancée
# aussitôt : en production, elle ne doit traiter que les marqueurs plus vieux que le plus long
# délai de réponse d'un fournisseur (option `--age`), faute de quoi elle reprendrait un appel
# encore en cours. Deux améliorations supprimeraient la surestimation : interroger le fournisseur
# sur la consommation réelle d'un appel interrompu, ou noter dans le marqueur que le fournisseur a
# été sollicité (une écriture Redis de plus par appel).

# %% [markdown]
# ## E6. Impact de la modélisation Cassandra
#
# **Questions.** (a) Le journal est écrit dans une table par besoin de lecture. Que coûterait le
# même besoin sans table dédiée ? (b) La dépense d'une équipe est-elle mieux recalculée à partir du
# journal, ou lue dans la table d'usage que l'application consolide ? (c) Qu'apporte le découpage
# des partitions par jour, et que coûte-t-il ? (d) Que coûte la duplication, à l'écriture et à la
# suppression ?
#
# **Protocole.** Trois journaux générés avec la même graine, « petit » (4 jours), « moyen »
# (30 jours) et « grand » (60 jours, trafic × 2,5), sont chargés dans trois keyspaces créés pour
# l'occasion, puis supprimés.
# (a) Besoin : *« les appels en erreur d'un modèle, un jour donné »*, pour le couple (modèle, jour)
# qui compte le plus d'erreurs. Cinq façons, 30 mesures chacune : la table dédiée ; l'index
# secondaire sur `statut` interrogé sans clé de partition ; `ALLOW FILTERING` sur le jour et le
# modèle ; `ALLOW FILTERING` sur le modèle seul ; la lecture de la partition du jour de chacune des
# 16 applications. Le nombre de lignes réellement lues par Cassandra est relevé dans la trace de
# chaque requête (TRACING n'est pas une notion du cours : il ne sert ici que d'instrument de
# mesure, comme MONITOR pour Redis au notebook 2).
# (b) Dépense de l'équipe « recherche » sur un mois, par les deux sources, 30 mesures chacune.
# (c) Sur le grand journal : taille des partitions avec et sans le jour dans la clé de partition ;
# une table sans le jour est construite pour deux applications, et trois lectures courantes y sont
# comparées.
# (d) Sur le petit journal : 200 consignations d'un appel contre 200 insertions dans une seule
# table ; effacement de journées d'application, copie par copie.

# %%
r6 = e6_modelisation.executer(ctx)

# %%
figures(r6)

# %% [markdown]
# **Analyse.**
#
# - *La table dédiée lit exactement ce qu'elle rend*, et sa durée ne dépend pas de la taille du
#   journal : la clé de partition `(modele_id, jour)` désigne une partition, et `statut`, première
#   colonne de clustering, y délimite un intervalle contigu.
# - *L'index secondaire lit toutes les lignes qui portent la valeur cherchée, dans toute la table.*
#   Pour une valeur rare (`erreur`), c'est peu, et la durée reste acceptable bien qu'elle croisse
#   avec le journal. Pour une valeur fréquente (`ok`), l'index lit des dizaines de milliers de
#   lignes pour en rendre une trentaine, et devient plusieurs centaines de fois plus lent que la table
#   dédiée. Un index secondaire sur une colonne à peu de valeurs n'a de sens qu'à l'intérieur
#   d'une partition : c'est ainsi que le projet l'emploie (requête Q10 du notebook 1).
# - *`ALLOW FILTERING` n'a pas un coût, il en a deux.* Quand le filtre porte sur une colonne de la
#   clé de partition (le jour), Cassandra parcourt les partitions mais ne lit que celles du jour :
#   la trace le montre, quelques milliers de lignes lues. Quand il porte sur une colonne ordinaire
#   seule (le modèle), toute la table est lue (près de 180 000 lignes pour en rendre une vingtaine) et la durée
#   croît en proportion du journal. La mise en garde du cours vise ce second cas ; la mesure montre
#   pourquoi une même clause peut sembler inoffensive sur un petit jeu de données.
# - *La lecture des partitions du jour* (16 requêtes) est la plus lente sur le petit journal, et
#   son coût dépend du nombre d'applications : c'est déporter dans l'application le travail d'une
#   table qui manque.
# - *Sur le petit journal, rien ne distingue vraiment les approches* : toutes répondent en une
#   milliseconde ou à peine plus, sauf la dernière. La mesure ne justifie la table dédiée qu'avec la
#   croissance. C'est une raison de plus pour mesurer à plusieurs tailles, et un argument honnête
#   contre la multiplication des tables : celle-ci n'existe que parce que le besoin (suivre les
#   incidents d'un modèle) est fréquent et que le journal grossit sans fin.
# - *Dépense d'une équipe.* Par le journal, il faut lire une partition par application et par
#   jour : la durée croît avec le nombre de jours et le trafic. Par la table d'usage, une seule
#   partition de quelques centaines de lignes suffit, et les totaux sont identiques. Le prix est
#   ailleurs : la table d'usage est calculée par l'application (Cassandra n'offre ici ni
#   agrégat de groupe ni compteur), elle n'est juste que si la consolidation a tourné, et elle
#   ignore les appels du jour tant que ce n'est pas fait. Le budget de Redis est donc reconstruit à
#   partir du journal, qui fait foi ; la table d'usage sert les tableaux de bord.
# - *Le découpage par jour n'accélère rien.* Lire les vingt derniers appels ou une journée entière
#   coûte le même temps avec ou sans le jour dans la clé de partition, et le découpage coûte
#   quand la lecture enjambe plusieurs jours (une requête par jour remonté). Ce qu'il apporte est
#   ailleurs : des partitions dont la taille est bornée par une journée de trafic, alors que la
#   partition par application seule grossit sans limite. Au volume du projet, la table sans le jour
#   tiendrait des années ; le découpage est une précaution pour la croissance, payée par un peu de
#   complexité de lecture, et il rend la purge d'une journée triviale.
# - *La duplication se paie à l'écriture, et surtout à la suppression.* Consigner un appel dans
#   toutes les tables coûte quatre requêtes au lieu d'une, soit environ quatre fois plus de temps ;
#   c'est le prix accepté pour des lectures en une partition. Effacer une journée coûte deux
#   requêtes par appel, parce qu'il faut d'abord lire les identifiants pour retrouver chaque
#   copie. Un modèle dénormalisé rend la suppression laborieuse ; le projet ne la pratique que pour
#   le droit à l'effacement (scénario S11).
#
# **Limites.** Un seul nœud et un facteur de réplication de 1 : une requête sans clé de partition
# interrogerait tous les nœuds d'une vraie grappe, et l'écart avec la table dédiée y serait plus
# grand que celui mesuré ici. Les données viennent d'être écrites : une partie est encore en
# mémoire, aucune suppression n'a laissé de marqueurs à enjamber, aucune compaction n'a eu lieu.
# Le couple (modèle, jour) est celui qui compte le plus d'erreurs ; les autres en ont moins, et
# l'écart relatif serait encore plus marqué. Le plus grand journal compte 180 000 appels : c'est
# assez pour voir les tendances, pas pour atteindre les tailles où une partition devient un
# problème.

# %% [markdown]
# ## Synthèse
#
# | Expérience | Ce que la mesure établit | Décision dans le projet |
# |---|---|---|
# | E1 cache | lecture dix fois plus rapide dans Redis ; un échec du cache coûte plus qu'une lecture directe ; le coût facturé baisse comme le taux de cache | profil en cache 300 s (Cache-Aside) ; réponses resservies seulement à température 0 |
# | E2 expiration | fenêtre fixe : jusqu'à deux fois le quota autour d'un changement ; mémoire bornée par débit × durée de vie ; Cassandra expire à la seconde près | fenêtre fixe pour le quota, variante glissante disponible ; échéances courtes dans Redis, longues dans Cassandra |
# | E3 index | recherche sans index proportionnelle au catalogue ; intersection de l'ordre de la milliseconde ; index combiné en temps constant ; écriture quatre fois plus chère | index tenus par une seule fonction d'écriture ; index combiné pour le routage, intersection pour le reste |
# | E4 concurrence | sans protection, le plafond est franchi dès deux clients ; `WATCH` exact mais sensible à la contention ; « incrémenter puis corriger » rapide mais refuse parfois à tort ; un solde hors transaction ne se reprend pas | budget réservé sous `WATCH`, soldé dans une transaction ; verrou réservé aux opérations longues |
# | E5 cohérence | après un arrêt, l'écart est égal aux réservations en suspens ; la réconciliation le referme, en surestimant quand l'issue est inconnue ; une copie fausse l'est au plus pendant sa durée de vie | ordre des écritures, marqueur d'appel en cours, réconciliation ; effacement du cache à la révocation, durée de vie en filet |
# | E6 modélisation | la table dédiée ne dépend pas de la taille du journal ; index et filtrage en dépendent ; le découpage par jour borne les partitions sans rien accélérer ; la duplication se paie à la suppression | une table par besoin fréquent ; index secondaire seulement dans une partition ; aucun `ALLOW FILTERING` dans le code métier |
#
# Trois résultats m'ont surpris : à la taille réelle du catalogue, les index Redis ne font gagner
# qu'une demi-milliseconde ; le découpage par jour n'accélère aucune lecture ; et `WATCH` n'est pas
# la façon la plus rapide de protéger un compteur. Les trois choix restent justifiés, mais pour une
# autre raison que la vitesse (croissance du catalogue, taille des partitions, exactitude).

# %%
banc.fermer_banc(ctx)
print("Banc d'essai fermé : keyspace et clés des expériences supprimés.")
