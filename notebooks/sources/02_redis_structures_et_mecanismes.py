# %% [markdown]
# # 2. Redis : structures et mécanismes
#
# Redis porte tout ce que la passerelle doit décider ou afficher pendant un appel, en quelques
# millisecondes : la clé est-elle valable, le quota est-il atteint, le budget le permet-il, la
# réponse existe-t-elle déjà, quel modèle choisir. Ce notebook passe en revue chaque structure
# utilisée, la raison de ce choix, les commandes envoyées et les mécanismes associés : durées de
# vie, compteurs atomiques, opérations ensemblistes, recherche multicritère, classements,
# transactions, concurrence.
#
# Les fonctions montrées sont celles du module `aiguilleur.redis_db`. Les lignes « Redis › » sont les
# commandes reçues par le serveur pendant l'exécution de la cellule. Elles sont relevées avec
# `MONITOR`, commande de diagnostic employée ici comme instrument d'observation : aucune
# fonctionnalité du projet ne s'en sert.
#
# Les lectures portent sur les données du projet (préfixe `aiguilleur:`). Les écritures de
# démonstration portent le préfixe `aiguilleur:demo:` et sont supprimées à la fin du notebook.

# %%
import sys
import time
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path.cwd().parent / "src"))

from aiguilleur import affichage as A
from aiguilleur import argent, carnet
from aiguilleur.cassandra_db import catalogue as catalogue_c
from aiguilleur.connexions import ouvrir
from aiguilleur.domaine import Modele, Tarif
from aiguilleur.empreintes import empreinte_cle, empreinte_requete
from aiguilleur.redis_db import cache, catalogue, classements, controle, entretien, fournisseurs, sessions, verrous
from aiguilleur.redis_db.cles import Cles
from aiguilleur.scenarios import simultanement

ctx = ouvrir()
r, cles = ctx.r, ctx.cles
demo = Cles("aiguilleur:demo")        # préfixe des écritures de démonstration
entretien.vider(r, demo)
JOUR = "2026-12-11"                   # dernier jour complet du jeu de données
print(f"Redis {r.info('server')['redis_version']} · {ctx.config.redis_hote}:{ctx.config.redis_port} · "
      f"base {ctx.config.redis_base} · préfixe des clés : {cles.p}")

# %% [markdown]
# ## 1. Ce que Redis contient
#
# Toutes les clés sont construites dans un seul module, `redis_db/cles.py`, selon la forme
# `<préfixe>:<famille>:<identifiant>[:<précision>]`. Le préfixe isole le projet dans l'instance, la
# famille dit le rôle de la clé, l'identifiant fixe la granularité : un modèle, une clé d'API et sa
# fenêtre de temps, une équipe et son mois, une session.

# %%
A.tableau([[f, t, n] for f, t, n in entretien.inventaire(r, cles)], ["famille de clés", "type", "nombre de clés"])

# %% [markdown]
# Cet inventaire parcourt l'espace de clés avec `SCAN`. C'est un outil d'exploitation, rangé à part
# dans `redis_db/entretien.py` : aucun besoin métier ne passe par `SCAN` ni par `KEYS`. Chaque
# lecture de la passerelle connaît le nom exact de la clé qu'elle lit, ou passe par un index.
#
# | Besoin | Structure | Raison du choix |
# |---|---|---|
# | réponse réutilisable ; suspension d'un fournisseur ; verrou | STRING avec durée de vie | valeur lue et écrite en bloc ; `SET … NX EX` pose la clé et son échéance en une commande |
# | compteur de quota, génération du cache | STRING numérique | `INCR` est atomique |
# | fiche d'un modèle, profil d'une clé, budget, état d'une session, compteurs de l'heure | HASH | champs lus ou incrémentés un par un (`HMGET`, `HINCRBY`) ; une seule clé, donc une seule durée de vie |
# | modèles par tâche, par fournisseur, par statut ; modèles autorisés d'une application | SET | appartenance (`SISMEMBER`) et opérations ensemblistes (`SINTER`, `SUNION`, `SDIFF`) |
# | index par prix, contexte, qualité ; classements ; sessions actives ; appels en cours | ZSET | tri par score, lecture d'une plage de scores, rang d'un membre |
# | derniers appels, derniers échanges d'une session | LIST | ordre d'arrivée ; `LPUSH` + `LTRIM` bornent la taille |

# %%
exemples = [cles.modele("aquilon-moyen"), cles.idx_tache("code"), cles.idx_prix(), cles.idx_combine("code"),
            cles.budget("recherche", "2026-12"), cles.classement(classements.MODELES_APPELS, JOUR), cles.recents()]
A.tableau([[k, r.type(k), r.object("encoding", k), {-1: "aucune"}.get(r.ttl(k), f"{r.ttl(k)} s")] for k in exemples],
          ["clé", "TYPE", "OBJECT ENCODING", "durée de vie restante"])

# %% [markdown]
# `OBJECT ENCODING` montre la représentation interne : tant qu'une structure est petite, Redis la
# range dans un bloc compact (`listpack`) ; un ZSET volumineux deviendrait une `skiplist`. Les
# données de référence du catalogue n'expirent pas ; les classements et compteurs d'un jour
# s'effacent seuls après quarante jours.
#
# ## 2. STRING et durée de vie : le cache de réponses
#
# **Besoin.** Une requête strictement identique à une requête récente (même modèle, même prompt,
# température 0) ne doit pas être renvoyée au fournisseur : la réponse précédente est resservie.
#
# **Structure.** Une STRING par requête, nommée par l'empreinte SHA-256 de la requête, contenant la
# réponse en JSON. La réponse est toujours lue et écrite en entier : un HASH n'apporterait rien.
# `SET … EX` pose la valeur et sa durée de vie en une seule commande.

# %%
carnet.source(cache.ecrire, cache.lire)
generation = cache.generation(r, demo, "aquilon-moyen")
empreinte = empreinte_requete("aquilon-moyen", generation, "dialogue", 0.0, 256, "Quelle est la capitale de l'Australie ?")
with carnet.commandes_redis(r):
    avant = cache.lire(r, demo, empreinte)
    cache.ecrire(r, demo, empreinte, {"texte": "Canberra.", "modele": "aquilon-moyen", "tokens": 15}, duree=3)
    apres = cache.lire(r, demo, empreinte)
    reste = cache.duree_restante(r, demo, empreinte)
print("avant l'écriture :", avant)
print("après l'écriture :", apres, f"· expire dans {reste} s")
time.sleep(3.3)
print("3,3 s plus tard  :", cache.lire(r, demo, empreinte), f"· TTL = {cache.duree_restante(r, demo, empreinte)}")

# %% [markdown]
# **Interprétation.** La première lecture ne trouve rien (échec du cache), la deuxième trouve la
# réponse, la troisième ne trouve plus rien : la clé a expiré seule. `TTL` renvoie `-2` pour une
# clé qui n'existe pas (et `-1` pour une clé sans échéance). En production la durée est d'une heure ;
# elle est de trois secondes ici pour que l'expiration se voie.
#
# ### Invalider sans parcourir les clés
#
# **Besoin.** Quand un modèle change de version, toutes ses réponses en cache deviennent caduques.
# Les retrouver demanderait de parcourir les clés (`KEYS cache:rep:*`), ce qui est exclu.
#
# **Solution.** Un compteur par modèle, la *génération*, entre dans l'empreinte de la requête.
# L'incrémenter change toutes les empreintes futures : les anciennes réponses ne sont plus jamais
# demandées, et disparaissent à l'échéance de leur durée de vie.

# %%
carnet.source(cache.invalider_modele)
prompt = "Explique le théorème CAP en une phrase."
ancienne = empreinte_requete("aquilon-moyen", cache.generation(r, demo, "aquilon-moyen"), "dialogue", 0.0, 256, prompt)
cache.ecrire(r, demo, ancienne, {"texte": "…"}, duree=60)
with carnet.commandes_redis(r):
    nouvelle_generation = cache.invalider_modele(r, demo, "aquilon-moyen")
nouvelle = empreinte_requete("aquilon-moyen", nouvelle_generation, "dialogue", 0.0, 256, prompt)
A.tableau([["avant", ancienne[:16] + "…", "trouvée", f"{cache.duree_restante(r, demo, ancienne)} s"],
           ["après INCR", nouvelle[:16] + "…", "trouvée" if cache.lire(r, demo, nouvelle) else "absente", "—"]],
          ["génération", "empreinte de la même requête", "réponse en cache", "durée de vie"])

# %% [markdown]
# **Interprétation.** Une seule commande (`INCR`) invalide toutes les réponses du modèle, quel que
# soit leur nombre. Le prix : les anciennes réponses occupent de la mémoire jusqu'à leur expiration
# (une heure au plus). C'est un compromis assumé entre mémoire et simplicité.
#
# ## 3. Compteurs : le quota d'appels par minute
#
# **Besoin.** Une application a droit à N appels par minute. La vérification a lieu à chaque appel,
# pour des dizaines d'appels simultanés.
#
# **Structure.** Un compteur (STRING) par clé d'API et par fenêtre d'une minute. Le numéro de la
# fenêtre fait partie du nom de la clé : une nouvelle minute, c'est une nouvelle clé, et l'ancienne
# expire seule.

# %%
carnet.source(controle.compter_appel)
cle_api = empreinte_cle("oct_demo_cle-de-demonstration")
depart = time.time()
with carnet.commandes_redis(r, maximum=4):
    essais = [controle.compter_appel(r, demo, cle_api, quota=3, fenetre=60, instant=depart) for _ in range(5)]
suivante = controle.compter_appel(r, demo, cle_api, quota=3, fenetre=60, instant=depart + 60)
A.tableau([[f"appel {i}", ok, compte] for i, (ok, compte, _) in enumerate(essais, start=1)]
          + [["premier appel de la minute suivante", suivante[0], suivante[1]]], ["", "autorisé", "compteur de la fenêtre"])
compte, duree = controle.appels_dans_la_fenetre(r, demo, cle_api, 60, instant=depart)
print(f"Compteur de la première fenêtre : {compte} · il expire dans {duree} s.")

# %% [markdown]
# **Interprétation.** `INCR` renvoie la nouvelle valeur : la passerelle compare cette valeur au
# quota, sans jamais lire puis écrire. Deux appels simultanés obtiennent forcément deux valeurs
# différentes. `EXPIRE` part dans la même transaction que `INCR` : un compteur ne peut pas rester
# sans échéance si le client s'arrête entre les deux. Les appels refusés sont comptés (le compteur
# vaut 5) : c'est le nombre de tentatives, utile au diagnostic. Seule la première des cinq
# transactions est affichée en entier ; les suivantes sont identiques.
#
# **Limite.** La fenêtre est calée sur l'horloge. Une application peut envoyer N appels à la fin
# d'une minute et N au début de la suivante, soit 2N en quelques secondes. La variante à fenêtre
# glissante tient un ZSET des instants d'appel et compte ceux des soixante dernières secondes.

# %%
carnet.source(controle.compter_appel_glissant)
lignes = []
for decalage in (0, 10, 20, 30, 61, 71):
    autorise, compte = controle.compter_appel_glissant(r, demo, cle_api, quota=3, fenetre=60, instant=depart + decalage)
    lignes.append([f"t + {decalage} s", autorise, compte])
A.tableau(lignes, ["instant de l'appel", "autorisé", "appels dans les 60 dernières secondes"])

# %% [markdown]
# **Interprétation.** L'appel à t + 30 s est refusé (trois appels dans la fenêtre). À t + 61 s,
# l'appel de t + 0 est sorti de la fenêtre : `ZREMRANGEBYSCORE` l'a retiré, et l'appel passe. La
# fenêtre glissante est exacte, mais coûte un membre de ZSET par appel au lieu d'un entier par
# minute. La passerelle utilise la fenêtre fixe ; l'expérience 2 mesure l'écart entre les deux.
#
# ## 4. HASH : fiches, profils, budgets
#
# **Besoin.** La fiche d'un modèle est lue à chaque appel, souvent pour deux ou trois champs
# seulement (statut, prix). Le budget d'une équipe est incrémenté à chaque appel.
#
# **Structure.** Un HASH par objet. Contrairement à une STRING contenant du JSON, un HASH permet de
# lire quelques champs (`HMGET`) et d'en incrémenter un (`HINCRBY`) sans réécrire l'objet, donc sans
# risquer d'écraser la modification d'un autre client sur un autre champ.

# %%
with carnet.commandes_redis(r):
    fiche = catalogue.lire_fiche(r, cles, "aquilon-moyen")
    statut, prix = catalogue.lire_champs(r, cles, "aquilon-moyen", "statut", "prix_mixte")
    budget = controle.lire_budget(r, cles, "recherche", "2026-12")
A.fiche(list(fiche.items()))
print(f"\nHMGET → statut = {statut}, prix mixte = {prix} € par million de tokens")
print(f"Budget de l'équipe recherche : {argent.texte(budget['engage'])} engagés sur {argent.texte(budget['plafond'])}")

# %% [markdown]
# Toutes les valeurs d'un HASH sont du texte : les prix y restent des chaînes décimales exactes, et
# les montants du budget sont des micro-euros entiers. Un appel coûte souvent moins d'un
# millième d'euro : un compteur entier s'incrémente sans erreur d'arrondi, ce qu'un nombre flottant
# ne garantit pas.
#
# ### Le profil d'une clé d'API, avec sa durée de vie
#
# Le profil (application, équipe, quota) et les modèles autorisés viennent de Cassandra. Ils sont
# copiés dans Redis pour cinq minutes : un HASH pour le profil, un SET pour les modèles autorisés.

# %%
carnet.source(controle.ecrire_profil)
profil = {"app_id": "demo-app", "equipe_id": "demo-equipe", "statut": "active", "quota_par_minute": "3",
          "type": "assistant", "cache": "oui"}
with carnet.commandes_redis(r):
    controle.ecrire_profil(r, demo, cle_api, profil, {"demo-a", "demo-b", "demo-c"}, duree=300)
    lu = controle.lire_profil(r, demo, cle_api)
    autorise = controle.modele_autorise(r, demo, "demo-app", "demo-b")
    interdit = controle.modele_autorise(r, demo, "demo-app", "boree-ultra")
print()
A.fiche([("profil lu (HGETALL)", lu), ("durée de vie restante", f"{controle.duree_restante_du_profil(r, demo, cle_api)} s"),
         ("demo-b autorisé ?", autorise), ("boree-ultra autorisé ?", interdit)])

# %% [markdown]
# **Interprétation.** Le HASH et le SET sont écrits dans une seule transaction : un lecteur ne peut
# pas voir le profil sans la liste des modèles. Les deux expirent en même temps. La vérification
# « ce modèle est-il autorisé ? » est un `SISMEMBER`, en temps constant.
#
# ## 5. SET : index et opérations ensemblistes
#
# **Besoin.** Retrouver les modèles par caractéristique : ceux qui savent coder, ceux d'un
# fournisseur, ceux qui sont actifs.
#
# **Structure.** Un HASH ne s'interroge que par sa clé. Pour chaque valeur de critère, l'application
# tient donc un SET d'identifiants : `idx:modeles:tache:code`, `idx:modeles:fournisseur:boree`,
# `idx:modeles:statut:actif`. Combiner des critères revient à combiner des ensembles.

# %%
carnet.source(catalogue.sachant_tout_faire, catalogue.sachant_faire_au_moins)
with carnet.commandes_redis(r):
    tout = catalogue.sachant_tout_faire(r, cles, ["code", "raisonnement", "vision"])
    au_moins = catalogue.sachant_faire_au_moins(r, cles, ["vision", "raisonnement"])
    sans_code = r.sdiff(cles.idx_fournisseur("boree"), cles.idx_tache("code"))
    nombre = r.scard(cles.idx_tache("code"))
A.tableau([["SINTER", "savent coder ET raisonner ET lire une image", tout],
           ["SUNION", "savent lire une image OU raisonner", au_moins],
           ["SDIFF", "modèles de boree qui ne savent PAS coder", sans_code],
           ["SCARD", "nombre de modèles sachant coder", nombre]], ["commande", "question", "réponse"],
          largeurs_max={"réponse": 42})

# %% [markdown]
# **Interprétation.** Chaque question est une commande, exécutée côté serveur, sans lire une seule
# fiche. Les trois opérations du cours (intersection, union, différence) correspondent à « et »,
# « ou », « sauf ».
#
# ## 6. ZSET : index triés
#
# **Besoin.** « Le modèle le moins cher », « les modèles entre 0,50 € et 2 € », « ceux dont la
# qualité dépasse 90 » : des critères de plage et de tri, qu'un SET ne sait pas servir.
#
# **Structure.** Un ZSET par critère numérique. Le membre est l'identifiant du modèle, le score est
# la valeur : prix mixte, fenêtre de contexte, indice de qualité.

# %%
with carnet.commandes_redis(r):
    moins_chers = r.zrange(cles.idx_prix(), 0, 2, withscores=True)
    entre = r.zrange(cles.idx_prix(), 0.5, 2.0, byscore=True, withscores=True)
    excellents = r.zcount(cles.idx_qualite(), 90, "+inf")
    place, score = r.zrank(cles.idx_prix(), "aquilon-moyen"), r.zscore(cles.idx_prix(), "aquilon-moyen")
A.tableau([["les trois moins chers", ", ".join(f"{m} ({p:g})" for m, p in moins_chers)],
           ["prix mixte entre 0,50 et 2,00 €", ", ".join(f"{m} ({p:g})" for m, p in entre)],
           ["modèles de qualité ≥ 90", excellents],
           ["aquilon-moyen", f"rang {place} par prix croissant (le rang 0 est le moins cher) · prix {score:g} €"]],
          ["question", "réponse"], largeurs_max={"réponse": 64})

# %% [markdown]
# ### Un index combiné pour la question la plus fréquente
#
# La passerelle pose sans cesse la même question : « quel est le modèle actif le moins cher
# pour cette tâche ? ». Plutôt que d'intersecter trois index à chaque appel, on tient un ZSET
# par tâche, `idx:modeles:actifs:<tâche>:prix`, qui contient déjà la réponse triée.

# %%
carnet.source(catalogue.moins_chers_pour)
with carnet.commandes_redis(r):
    premier = catalogue.moins_chers_pour(r, cles, "code", 3)
    plafonne = catalogue.moins_chers_pour(r, cles, "raisonnement", 2, prix_max=4.0)
print("\nles trois modèles actifs les moins chers pour coder :", ", ".join(f"{m} ({p:g})" for m, p in premier))
print("deux modèles actifs de raisonnement à moins de 4 €  :", ", ".join(f"{m} ({p:g})" for m, p in plafonne))

# %% [markdown]
# **Interprétation.** Une commande, un aller-retour. Le prix de cet index est payé à l'écriture :
# chaque changement de statut, de tarif ou de tâches doit le mettre à jour (section 8).
# L'expérience 3 compare les trois façons de répondre : lire toutes les fiches, intersecter les
# index simples, lire l'index combiné.
#
# ## 7. Recherche multicritère
#
# **Besoin.** L'écran « Catalogue » filtre les modèles par tâches, fournisseur, prix maximal,
# contexte minimal, qualité minimale, et trie le résultat.
#
# **Solution.** Combiner les index sans lire aucune fiche :
#
# 1. chaque critère d'égalité désigne un SET ;
# 2. chaque critère de plage est matérialisé dans un ZSET temporaire par `ZRANGESTORE … BYSCORE` ;
# 3. `ZINTERSTORE` intersecte le tout. L'option `WEIGHTS` met un poids 1 sur l'index du tri et 0
#    sur les autres : le score du résultat est alors la valeur de tri, et elle seule ;
# 4. `ZRANGE` lit les premiers résultats, `UNLINK` supprime les clés temporaires.

# %%
carnet.source(catalogue.rechercher)

# %%
criteres = catalogue.Criteres(taches=("code",), prix_max=2.0, qualite_min=75, tri="qualite", limite=5)
with carnet.commandes_redis(r):
    resultat = catalogue.rechercher(r, cles, criteres)
print("\nRedis, par les index :", ", ".join(f"{m} ({v:g})" for m, v in resultat))

reference = sorted(((m.modele_id, float(m.qualite)) for m in catalogue_c.tous_les_modeles(ctx.db)
                    if m.statut == "actif" and "code" in m.taches and m.prix_mixte <= 2 and m.qualite >= 75),
                   key=lambda x: -x[1])[:5]
print("Cassandra, en filtrant :", ", ".join(f"{m} ({v:g})" for m, v in reference))
print("Résultats identiques  :", resultat == reference)

# %% [markdown]
# **Interprétation.** La seconde ligne pose la même question à Cassandra, la base de référence, en
# lisant toutes les fiches et en filtrant dans l'application : les deux résultats coïncident. Toute la recherche part dans une transaction `MULTI`/`EXEC` : un
# seul aller-retour, et aucune mise à jour du catalogue ne peut s'intercaler entre deux étapes. Les
# clés temporaires portent un suffixe aléatoire (deux recherches simultanées ne se gênent pas) et
# une durée de vie de trente secondes, filet de sécurité si le client s'arrête avant `UNLINK`.

# %%
autres = [
    ("vision ou traduction, chez ceres, du moins cher au plus cher",
     catalogue.Criteres(une_tache_parmi=("vision", "traduction"), fournisseur="ceres", tri="prix")),
    ("dialogue, contexte d'au moins 200 000 tokens, plus grand contexte d'abord",
     catalogue.Criteres(taches=("dialogue",), contexte_min=200_000, tri="contexte")),
    ("code et raisonnement, entre 1 et 5 €, meilleure qualité d'abord",
     catalogue.Criteres(taches=("code", "raisonnement"), prix_min=1.0, prix_max=5.0, tri="qualite")),
    ("tous statuts confondus : raisonnement, qualité ≥ 89",
     catalogue.Criteres(taches=("raisonnement",), statut=None, qualite_min=89, tri="qualite")),
]
A.tableau([[question, ", ".join(f"{m} ({v:g})" for m, v in catalogue.rechercher(r, cles, c))] for question, c in autres],
          ["recherche", "résultat (valeur de tri)"], largeurs_max={"recherche": 40, "résultat (valeur de tri)": 54})

# %% [markdown]
# ## 8. Tenir les index à jour
#
# Redis ne maintient aucun index : c'est l'application qui inscrit et retire les identifiants.
# Écrire la fiche sans ses index, ou l'inverse, laisserait le catalogue incohérent. La fonction
# `projeter` fait donc tout dans une transaction, sous `WATCH` : elle doit lire l'ancienne
# fiche pour savoir de quels index retirer le modèle, et cette lecture ne doit pas être périmée au
# moment d'écrire.
#
# Démonstration sur un petit catalogue de trois modèles, sous le préfixe `aiguilleur:demo:`.

# %%
def modele_demo(identifiant, fournisseur, taches, prix_entree, prix_sortie, qualite, statut="actif"):
    return Modele(identifiant, fournisseur, identifiant, "v1", statut, set(taches.split()), 64_000, 2048, qualite,
                  Tarif(Decimal(prix_entree), Decimal(prix_sortie)))


def etat_des_index():
    return {"tache:code": r.smembers(demo.idx_tache("code")), "tache:resume": r.smembers(demo.idx_tache("resume")),
            "statut:actif": r.smembers(demo.idx_statut("actif")), "statut:inactif": r.smembers(demo.idx_statut("inactif")),
            "prix": ", ".join(f"{m} ({p:g})" for m, p in r.zrange(demo.idx_prix(), 0, -1, withscores=True)),
            "actifs:code:prix": ", ".join(f"{m} ({p:g})" for m, p in r.zrange(demo.idx_combine("code"), 0, -1, withscores=True))}


for m in (modele_demo("demo-a", "demo-f1", "code dialogue", "0.40", "1.60", 80),
          modele_demo("demo-b", "demo-f1", "code", "0.90", "2.70", 86),
          modele_demo("demo-c", "demo-f2", "dialogue resume", "0.10", "0.40", 60)):
    catalogue.projeter(r, demo, m)
avant = etat_des_index()

carnet.source(catalogue.projeter)
# demo-a change de tâches (code → resume), de tarif, et devient inactif
with carnet.commandes_redis(r):
    tentatives = catalogue.projeter(r, demo, modele_demo("demo-a", "demo-f1", "dialogue resume", "0.50", "2.00", 80, "inactif"))
apres = etat_des_index()
print()
A.tableau([[nom, avant[nom], apres[nom]] for nom in avant], ["index", "avant", "après la mise à jour de demo-a"],
          largeurs_max={"avant": 36, "après la mise à jour de demo-a": 36})

# %% [markdown]
# **Interprétation.** La transaction retire `demo-a` de l'index des modèles sachant coder, de
# celui des actifs et de l'index combiné, puis l'inscrit dans ceux qui correspondent à sa nouvelle
# fiche, et met à jour son score de prix. Entre `MULTI` et `EXEC`, aucun autre client ne voit
# d'état intermédiaire.
#
# Que se passe-t-il si l'on modifie la fiche sans passer par `projeter` ?

# %%
actifs_sachant_coder = catalogue.Criteres(taches=("code",))
catalogue.modifier_fiche_seule(r, demo, "demo-b", {"statut": "inactif"})        # la fiche seule, sans les index
print("fiche de demo-b, champ statut       :", catalogue.lire_champs(r, demo, "demo-b", "statut")[0])
print("modèles actifs sachant coder        :", catalogue.rechercher(r, demo, actifs_sachant_coder), "← demo-b y figure encore")

# Réparation : reconstruire fiches et index à partir de la référence (ici, les trois modèles tels qu'ils doivent être)
reference_demo = [modele_demo("demo-a", "demo-f1", "dialogue resume", "0.50", "2.00", 80, "inactif"),
                  modele_demo("demo-b", "demo-f1", "code", "0.90", "2.70", 86, "inactif"),
                  modele_demo("demo-c", "demo-f2", "dialogue resume", "0.10", "0.40", 60)]
catalogue.remplacer_tout(r, demo, reference_demo, {"code", "dialogue", "resume"}, {"demo-f1", "demo-f2"})
print("après reconstruction                :", catalogue.rechercher(r, demo, actifs_sachant_coder))
print("autorisés pour demo-app, mais inactifs (SDIFF) :", catalogue.autorises_indisponibles(r, demo, "demo-app"))

# %% [markdown]
# **Interprétation.** La fiche dit « inactif », l'index dit encore « actif » : la recherche renvoie
# un modèle qui ne devrait plus être proposé. C'est le risque propre aux index tenus par
# l'application. Une fois la fiche et les index en désaccord, `projeter` ne suffit plus à réparer,
# puisqu'il se fie à l'ancienne fiche pour savoir de quels index retirer le modèle : il faut
# reconstruire à partir de la référence. Le projet s'en protège de trois façons : toutes les
# écritures passent par `projeter` ; `./aiguilleur verifier` compare fiches et index ; en cas d'écart,
# `./aiguilleur reconcilier` reconstruit le catalogue Redis depuis Cassandra en une transaction
# (scénario S6).
#
# La dernière ligne applique `SDIFF` à un besoin métier : parmi les modèles autorisés d'une
# application, lesquels ne sont plus actifs ?
#
# ## 9. Classements
#
# **Besoin.** Afficher en direct les modèles les plus appelés, les plus coûteux, les plus lents, et
# les applications qui dépensent le plus ; sur un jour ou sur une semaine.
#
# **Structure.** Un ZSET par classement et par jour. À chaque appel, `ZINCRBY` ajoute 1 (ou le
# coût, ou la durée) au score du modèle. Un ZSET par jour permet de laisser expirer les vieux jours
# et d'additionner ceux que l'on veut.

# %%
carnet.source(classements.noter_appel, classements.palmares)
jours = [f"2026-12-{j:02d}" for j in range(6, 13) if r.exists(cles.classement(classements.MODELES_COUT, f"2026-12-{j:02d}"))]
with carnet.commandes_redis(r):
    du_jour = classements.palmares(r, cles, classements.MODELES_APPELS, [JOUR], 5)
    de_la_semaine = classements.palmares(r, cles, classements.MODELES_COUT, jours, 5)
    place, score = classements.rang(r, cles, classements.MODELES_APPELS, JOUR, "boree-code")
print()
A.tableau([[i + 1, a[0], int(a[1]), b[0], argent.texte(int(b[1]))] for i, (a, b) in enumerate(zip(du_jour, de_la_semaine))],
          ["rang", f"plus appelés le {JOUR}", "appels", f"plus coûteux sur {len(jours)} jours", "dépense"])
print(f"boree-code : {place}e modèle le plus appelé du {JOUR}, avec {int(score)} appels.")

# %% [markdown]
# **Interprétation.** Le classement d'un jour est une lecture directe, du score le plus élevé au
# plus faible (`ZRANGE … REV`). Le classement de la semaine additionne les ZSET quotidiens avec
# `ZUNIONSTORE … AGGREGATE SUM` dans une clé temporaire, lue puis supprimée dans la même
# transaction. `ZREVRANK` donne la place d'un modèle sans lire le classement.
#
# Une moyenne ne s'incrémente pas. Pour la durée moyenne par modèle, on tient deux classements
# additifs (somme des durées, nombre d'appels) et l'on divise à la lecture :

# %%
carnet.source(classements.latences_moyennes)
A.tableau([[m, f"{d:.0f} ms"] for m, d in classements.latences_moyennes(r, cles, JOUR)[:5]],
          [f"modèles les plus lents le {JOUR}", "durée moyenne"])

# %% [markdown]
# ## 10. LIST : les derniers appels
#
# **Besoin.** L'écran « Trafic en direct » affiche les derniers appels, toutes applications
# confondues. Seuls les plus récents intéressent.
#
# **Structure.** Une LIST : `LPUSH` ajoute en tête, `LTRIM` coupe au-delà de la taille voulue. La
# liste ne grossit jamais. Dans la passerelle, ces deux commandes partent dans la transaction qui
# règle l'appel, avec les compteurs et les classements :

# %%
carnet.source(classements.pousser_recent)
with carnet.commandes_redis(r):
    with r.pipeline() as t:                      # une transaction, comme dans la passerelle
        classements.noter_appel(t, demo, JOUR, "demo-a", "demo-app", cout_micros=733, latence_ms=1250)
        classements.compter(t, demo, "2026121114", JOUR, {"appels": 1, "ok": 1})
        classements.pousser_recent(t, demo, {"appel": 1, "modele": "demo-a"}, garder=3)
        t.execute()
for numero in range(2, 6):
    with r.pipeline() as t:
        classements.pousser_recent(t, demo, {"appel": numero, "modele": "demo-a"}, garder=3)
        t.execute()
print("\nCinq appels poussés, trois gardés, le plus récent en tête :", [x["appel"] for x in classements.recents(r, demo)])
print("Compteurs de l'heure (HASH) :", classements.stats_heure(r, demo, "2026121114"))
print("Flux du projet, trois derniers appels :")
A.tableau([[x["instant"], x["app_id"], x["modele"], x["statut"]] for x in classements.recents(r, cles, 3)],
          ["instant", "application", "modèle", "statut"])

# %% [markdown]
# **Interprétation.** Une liste bornée est un historique récent à coût constant. Elle ne remplace
# pas le journal : l'historique complet et durable est dans Cassandra. Le HASH des compteurs de
# l'heure reçoit ses incréments (`HINCRBY`) dans la même transaction.
#
# ## 11. Sessions d'agents : trois structures pour un objet
#
# **Besoin.** Un agent enchaîne des dizaines d'appels dans une même session. La passerelle doit
# connaître son état (étapes, tokens, coût), garder les derniers échanges, lister les sessions
# actives, et oublier une session abandonnée.
#
# | Donnée | Structure | Mécanisme |
# |---|---|---|
# | état de la session | HASH | `HINCRBY` par champ ; `EXPIRE` repoussé à chaque étape (expiration glissante) |
# | derniers échanges | LIST | `LPUSH` + `LTRIM` |
# | sessions actives | ZSET | score = instant de dernière activité ; ménage par plage de score |

# %%
carnet.source(sessions.noter_etape, sessions.actives)
session_id = uuid.uuid1()
sessions.ouvrir(r, demo, session_id, "demo-app", "demo-equipe", "Débat de démonstration", duree=3)
for numero in range(1, 9):
    etape = sessions.prendre_numero_d_etape(r, demo, session_id)
    with carnet.commandes_redis(r, montrer=(numero == 8)):
        with r.pipeline() as t:
            sessions.noter_etape(t, demo, session_id, tokens=1200, cout_micros=350, echange=f"échange {etape}",
                                 duree=3, garder=6, instant=time.time())
            t.execute()
etat = sessions.lire(r, demo, session_id)
print(f"\nétat (HASH)     : {etat['etapes']} étapes · {etat['tokens']} tokens · {argent.texte(etat['cout_micros'])}"
      f" · expire dans {sessions.duree_restante(r, demo, session_id)} s")
print("échanges (LIST) :", sessions.echanges(r, demo, session_id))
print("actives (ZSET)  :", [s[:8] + "…" for s, _ in sessions.actives(r, demo, duree=3)])
time.sleep(3.3)
print("\n3,3 s sans activité :")
print("état (HASH)     :", sessions.lire(r, demo, session_id) or "{}  ← la session a expiré")
print("ZSET avant le ménage :", r.zcard(demo.sessions_actives()), "membre ·", "après :",
      len(sessions.actives(r, demo, duree=3)), "membre")

# %% [markdown]
# **Interprétation.** Huit étapes ont eu lieu, la liste n'en garde que six. Chaque étape repousse
# l'échéance du HASH et de la LIST : la session vit tant qu'elle est active, et disparaît trois
# secondes après la dernière étape (quinze minutes en production). `HINCRBY` attribue les numéros
# d'étape : deux agents de la même session n'obtiennent jamais le même.
#
# Un membre de ZSET ne peut pas expirer, seule une clé le peut. La session expirée figure donc
# encore dans `sessions:actives` jusqu'à la consultation suivante, qui retire d'abord les membres
# dont le score (dernière activité) est trop ancien (`ZREMRANGEBYSCORE`).
#
# ## 12. Transactions
#
# ### Ce que le serveur répond
#
# Entre `MULTI` et `EXEC`, les commandes ne sont pas exécutées : le serveur répond `QUEUED`. `EXEC`
# les exécute d'un bloc, sans qu'aucun autre client puisse s'intercaler, et renvoie la liste des
# résultats. `DISCARD` abandonne la file. Le dialogue ci-dessous est tenu à la main, sur une
# connexion dédiée, pour voir les réponses brutes.

# %%
a = carnet.Dialogue(r, "A")
compteur, texte = "aiguilleur:demo:compteur", "aiguilleur:demo:texte"
a("SET", texte, "douze")
a("MULTI")
a("INCR", compteur)
a("INCR", compteur)
a("EXEC")
print()
a("MULTI")
a("INCR", compteur)
a("DISCARD")
_ = a("GET", compteur)

# %% [markdown]
# ### Pas de retour en arrière
#
# Une transaction Redis n'est pas une transaction relationnelle : si une commande échoue pendant
# `EXEC`, les autres sont exécutées quand même, et rien n'est annulé.

# %%
a("MULTI")
a("INCR", compteur)
a("INCR", texte)                 # échouera à l'exécution : la valeur n'est pas un entier
a("INCR", compteur)
a("EXEC")
a("GET", compteur)
print()
a("MULTI")
a("INCR", compteur)
a("INCR")                        # erreur détectée dès la mise en file : commande mal formée
a("EXEC")
_ = a("GET", compteur)

# %% [markdown]
# **Interprétation.** Dans le premier cas, la deuxième commande échoue à l'exécution : les deux
# autres sont appliquées (le compteur passe de 2 à 4). Dans le second, l'erreur est détectée à la
# mise en file : `EXEC` refuse toute la transaction et le compteur ne bouge pas.
#
# Conséquence pour le projet : les transactions de la passerelle ne contiennent que des commandes
# qui ne peuvent pas échouer sur le type (chaque clé a un type fixé par son nom), et toute règle
# métier est vérifiée avant `MULTI`, jamais « pendant ».
#
# ### Vérifier puis écrire : `WATCH`
#
# **Besoin.** Réserver un montant sur le budget d'une équipe, à condition de ne pas dépasser le
# plafond. Il faut lire le montant engagé, le comparer, puis l'augmenter. Entre la lecture et
# l'écriture, un autre appel peut avoir consommé le budget.

# %%
b = carnet.Dialogue(r, "B")
budget_demo = demo.budget("demo-equipe", "2026-12")
controle.initialiser_budget(r, demo, "demo-equipe", "2026-12", plafond=1000, engage=700)
a("WATCH", budget_demo)
a("HMGET", budget_demo, "plafond", "engage")            # A lit 700 : il reste 300, sa réservation de 300 passe
b("HINCRBY", budget_demo, "engage", 300)                # entre-temps, B engage 300
a("MULTI")
a("HINCRBY", budget_demo, "engage", 300)
a("EXEC")                                               # (nil) : la clé surveillée a changé, rien n'est exécuté
a("HGET", budget_demo, "engage")
a.fermer()
b.fermer()

# %% [markdown]
# **Interprétation.** `EXEC` renvoie `(nil)` : la clé surveillée a été modifiée depuis `WATCH`, la
# transaction de A est abandonnée. Le montant engagé vaut 1000 et non 1300 : le plafond est
# respecté. A doit relire et recommencer ; il constatera alors que le budget est épuisé. C'est un
# verrouillage optimiste : personne n'attend, et seul celui qui a perdu la course recommence.
#
# La fonction de la passerelle fait exactement cela, dans une boucle :

# %%
carnet.source(controle.reserver)
controle.initialiser_budget(r, demo, "demo-equipe", "2026-12", plafond=1000, engage=0)
appel_id = uuid.uuid1()
with carnet.commandes_redis(r):
    reservation = controle.reserver(r, demo, "demo-equipe", "2026-12", 300, appel_id)
print("\n", reservation)
print("appels en cours :", controle.appels_en_cours(r, demo))

# %% [markdown]
# La transaction contient deux commandes : l'incrément du montant engagé, et l'inscription de
# l'appel parmi les appels en cours (ZSET, score = instant). Ce marqueur porte de quoi défaire
# la réservation si la passerelle s'arrête avant de la solder : c'est le point de départ de la
# réconciliation entre les deux bases (scénario S9).
#
# ## 13. Concurrence
#
# ### Un compteur partagé
#
# Seize clients incrémentent le même compteur, 250 fois chacun. Version naïve : lire la valeur
# (`GET`), ajouter 1 dans l'application, réécrire (`SET`). Version atomique : `INCR`.

# %%
naif, atomique = "aiguilleur:demo:concurrence:naif", "aiguilleur:demo:concurrence:incr"
r.delete(naif, atomique)


def incrementer(_):
    for _ in range(250):
        valeur = int(r.get(naif) or 0)           # lire…
        r.set(naif, valeur + 1)                  # … puis écrire : un autre client a pu écrire entre les deux
        r.incr(atomique)                         # une seule commande


simultanement(16, incrementer)
A.tableau([["GET puis SET", 4000, int(r.get(naif)), 4000 - int(r.get(naif))],
           ["INCR", 4000, int(r.get(atomique)), 4000 - int(r.get(atomique))]],
          ["méthode", "incréments demandés", "valeur finale", "incréments perdus"])

# %% [markdown]
# **Interprétation.** Avec « lire puis écrire », deux clients lisent la même valeur et écrivent le
# même résultat : un incrément est perdu à chaque collision. `INCR` n'en perd aucun, parce que le
# serveur exécute chaque commande entièrement avant de passer à la suivante.
#
# ### Le budget sous concurrence
#
# Même question pour la règle métier : 24 appels simultanés demandent chacun 100 micro-euros, sur
# un budget qui n'en permet que 5. Version naïve (lire, vérifier, écrire, sans `WATCH`) contre
# `controle.reserver`.

# %%
def reserver_naivement(equipe: str, montant: int) -> bool:
    """Lire, vérifier, puis écrire, sans surveillance. À ne pas faire."""
    cle = demo.budget(equipe, "2026-12")
    plafond, engage = r.hmget(cle, "plafond", "engage")
    if int(engage or 0) + montant > int(plafond):
        return False
    r.hincrby(cle, "engage", montant)
    return True


lignes = []
controle.initialiser_budget(r, demo, "naive", "2026-12", plafond=500, engage=0)
acceptes = sum(simultanement(24, lambda i: reserver_naivement("naive", 100)))
engage = controle.lire_budget(r, demo, "naive", "2026-12")["engage"]
lignes.append(["lire, vérifier, écrire", acceptes, engage, 500, "dépassé" if engage > 500 else "respecté", "—"])

controle.initialiser_budget(r, demo, "surveillee", "2026-12", plafond=500, engage=0)
reservations = simultanement(24, lambda i: controle.reserver(r, demo, "surveillee", "2026-12", 100, uuid.uuid1()))
engage = controle.lire_budget(r, demo, "surveillee", "2026-12")["engage"]
lignes.append(["WATCH / MULTI / EXEC", sum(x.acceptee for x in reservations), engage, 500,
               "dépassé" if engage > 500 else "respecté", sum(x.tentatives - 1 for x in reservations)])
A.tableau(lignes, ["méthode", "appels acceptés", "engagé", "plafond", "règle", "transactions recommencées"])
print("Tentatives par appel (WATCH) :", dict(sorted(Counter(x.tentatives for x in reservations).items())))

# %% [markdown]
# **Interprétation.** Sans surveillance, plusieurs appels lisent « engagé = 0 » en même temps et
# passent tous : le plafond est dépassé. Avec `WATCH`, exactement cinq appels sont acceptés. Le prix
# est le nombre de transactions recommencées, qui croît avec la concurrence sur une même clé ;
# l'expérience 4 le mesure pour 2 à 64 clients simultanés.
#
# ## 14. Réservation exclusive avec expiration
#
# **Besoin.** La réconciliation ne doit tourner qu'en un exemplaire à la fois ; et si le processus
# qui la mène s'arrête, la place doit se libérer seule.
#
# **Structure.** Une STRING posée par `SET … NX EX` : `NX` ne pose la clé que si elle n'existe pas
# (un seul gagnant), `EX` lui donne une échéance. La valeur est l'identité du titulaire.

# %%
carnet.source(verrous.prendre, verrous.rendre)
with carnet.commandes_redis(r):
    premier = verrous.prendre(r, demo, "reconciliation", "processus-A", duree=2)
    second = verrous.prendre(r, demo, "reconciliation", "processus-B", duree=2)
print(f"\nA prend le verrou : {premier} · B essaie à son tour : {second} · titulaire : {verrous.titulaire(r, demo, 'reconciliation')}")
print("B tente de rendre un verrou qui n'est pas le sien :", verrous.rendre(r, demo, "reconciliation", "processus-B"))
time.sleep(2.2)
print("2,2 s plus tard, le verrou de A a expiré. B le prend :", verrous.prendre(r, demo, "reconciliation", "processus-B", duree=30))
print("A, en retard, tente de le rendre :", verrous.rendre(r, demo, "reconciliation", "processus-A"),
      "· titulaire :", verrous.titulaire(r, demo, "reconciliation")[0])
print("B le rend :", verrous.rendre(r, demo, "reconciliation", "processus-B"))

# %% [markdown]
# **Interprétation.** Un seul client obtient la réservation. Elle se libère seule à l'échéance : un
# processus arrêté ne bloque personne. Le cas délicat est celui du titulaire en retard : son
# verrou a expiré, un autre l'a pris ; un simple `DEL` supprimerait la réservation de l'autre. La
# restitution vérifie donc la valeur sous `WATCH` avant de supprimer.
#
# **Limite.** L'échéance protège contre un processus arrêté, pas contre un processus lent : si A
# travaille plus longtemps que la durée du verrou, A et B travaillent en même temps. La durée doit
# dépasser largement celle du travail, et le travail protégé doit rester sans danger s'il est fait
# deux fois (la réconciliation l'est : voir le scénario S9).
#
# ## 15. Suspension d'un fournisseur
#
# **Besoin.** Après trois échecs consécutifs, ne plus solliciter un fournisseur pendant trente
# secondes, puis réessayer.
#
# **Structure.** Un compteur d'échecs (`INCR`, remis à zéro au premier succès) et une clé de
# suspension posée par `SET … NX EX`. La suspension se lève seule : personne n'a à s'en souvenir.

# %%
carnet.source(fournisseurs.noter_echec)
lignes = []
for numero in range(1, 5):
    echecs, posee = fournisseurs.noter_echec(r, demo, "demo-f1", seuil=3, duree=2)
    lignes.append([f"échec {numero}", echecs, posee, f"{fournisseurs.reste_de_suspension(r, demo, 'demo-f1')} s"])
A.tableau(lignes, ["", "échecs comptés", "suspension posée à l'instant", "suspension restante"])
time.sleep(2.2)
print("2,2 s plus tard, suspension restante :", fournisseurs.reste_de_suspension(r, demo, "demo-f1"), "s : le fournisseur est réessayé.")

# %% [markdown]
# **Interprétation.** La suspension est posée au troisième échec. Le quatrième ne la repose pas ni
# ne la prolonge (`NX`) : dix appels qui échouent ensemble ne rallongent pas l'attente dix fois.
#
# ## 16. Ce que Redis ne garde pas
#
# Tout ce qui précède peut être perdu sans perte d'information métier durable : les fiches, les
# profils et les budgets se reconstruisent depuis Cassandra ; les compteurs de quota et les
# réponses en cache repartent de zéro. Le scénario S10 vide Redis et montre la reconstruction. La
# persistance (RDB, AOF) et la réplication de Redis sont testées dans l'étude distribuée
# (`./aiguilleur etude D3` et `D4`).

# %%
supprimees = entretien.vider(r, demo)
print(f"{supprimees} clés de démonstration supprimées. Clés restantes sous aiguilleur:demo: :",
      sum(n for f, _, n in entretien.inventaire(r, demo)))
ctx.fermer()
