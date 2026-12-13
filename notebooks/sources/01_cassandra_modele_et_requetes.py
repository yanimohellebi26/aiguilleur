# %% [markdown]
# # 1. Cassandra : modèle de données et requêtes
#
# Ce notebook parcourt le modèle Cassandra de la passerelle et ses requêtes significatives.
# Pour chaque requête : le besoin métier, la requête CQL, la fonction Python qui
# l'exécute, le résultat obtenu sur le jeu de données, et son interprétation.
#
# Le code des requêtes n'est pas recopié ici : il est lu dans le module `aiguilleur.cassandra_db`,
# celui qu'utilisent aussi la passerelle et la ligne de commande. Les requêtes
# affichées après « CQL › » sont celles qui partent réellement vers le serveur, avec leurs paramètres.
#
# Prérequis : schéma créé et jeu de données chargé (`./aiguilleur schema creer`,
# `./aiguilleur donnees generer`, `./aiguilleur donnees charger`, `./aiguilleur redis initialiser`).

# %%
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path.cwd().parent / "src"))

from cassandra import ConsistencyLevel, InvalidRequest

from aiguilleur import affichage as A
from aiguilleur import carnet
from aiguilleur.cassandra_db import catalogue, comptes, journal, schema
from aiguilleur.connexions import ouvrir
from aiguilleur.domaine import Appel, Modele, Tarif, instant_de, nouvel_identifiant
from aiguilleur.empreintes import empreinte_cle
from aiguilleur.simulation.generateur import cle_de_demonstration

ctx = ouvrir()
db = ctx.db
JOUR = date(2026, 12, 11)          # dernier jour complet du jeu de données
INCIDENT = date(2026, 12, 3)       # jour de l'incident simulé chez le fournisseur ceres

local = db.executer_brut("SELECT cluster_name, release_version, data_center, partitioner FROM system.local").one()
print(f"Cassandra {local.release_version} · cluster « {local.cluster_name} » · {local.data_center} · "
      f"{local.partitioner.rsplit('.', 1)[-1]}")
print(f"Keyspace {ctx.config.keyspace} · réplication : {schema.replication(db, ctx.config)}")

# %% [markdown]
# ## 1. Le schéma
#
# Le modèle suit la démarche du cours : une table par besoin de lecture. On part des requêtes,
# pas des entités. Une même donnée est donc écrite dans plusieurs tables (dénormalisation), chacune
# rangée selon la clé par laquelle on la lira.

# %%
A.tableau([[t["table"], t["partition"], t["clustering"], t["colonnes"]] for t in schema.decrire(db, ctx.config)],
          ["table", "clé de partition", "colonnes de clustering", "colonnes"])

# %% [markdown]
# | Table | Besoin servi | Pourquoi cette clé |
# |---|---|---|
# | `fournisseurs`, `modeles`, `equipes`, `applications`, `cles_api` | lire une fiche par son identifiant | clé de partition = l'identifiant connu au moment de la lecture |
# | `modeles_par_fournisseur` | les modèles d'un fournisseur | partition = fournisseur ; quelques dizaines de lignes au plus |
# | `applications_par_equipe` | les applications d'une équipe | partition = équipe |
# | `appels_par_id` | retrouver un appel pour un diagnostic | partition = identifiant de l'appel (timeuuid) |
# | `appels_par_application_jour` | les derniers appels d'une application | partition = (application, jour) : bornée dans le temps ; clustering `appel_id DESC` : les plus récents d'abord |
# | `appels_par_modele_jour` | les appels d'un modèle, par statut | partition = (modèle, jour) ; clustering `statut, appel_id DESC` : les erreurs forment une tranche contiguë |
# | `appels_par_session` | les étapes d'une session d'agent, dans l'ordre | partition = session ; clustering `appel_id ASC` : ordre chronologique |
# | `sessions_par_application_jour` | les sessions d'une application un jour donné | partition = (application, jour) |
# | `usage_par_equipe_mois` | dépense et volume d'une équipe sur un mois | partition = (équipe, mois) ; clustering `jour DESC, app_id, modele_id` : un jour, ou une application d'un jour, est une tranche |
#
# Les instructions de création sont dans `cql/` (un fichier par étape). Voici celles des trois
# tables du journal, qui portent l'essentiel du volume :

# %%
texte = (Path.cwd().parent / "cql" / "03_tables.cql").read_text(encoding="utf-8")
for nom in ("appels_par_application_jour", "appels_par_modele_jour", "usage_par_equipe_mois"):
    debut = texte.index(f"CREATE TABLE IF NOT EXISTS {nom}")
    print(texte[debut:texte.index(";", debut) + 1], "\n")

# %% [markdown]
# ## 2. Lectures du catalogue et des comptes
#
# ### Q1. Fiche d'un modèle
#
# **Besoin.** Afficher la fiche complète d'un modèle : fournisseur, tâches prises en charge, tarif,
# modèles de repli. C'est aussi la lecture de secours de la passerelle quand la fiche manque dans Redis.
#
# **Modèle.** La clé de partition est l'identifiant du modèle. Trois notions du cours apparaissent
# dans cette ligne : un SET (`taches` : pas de doublon, pas d'ordre), une LIST (`secours` :
# l'ordre d'essai compte) et un type défini par l'utilisateur (`tarif`, déclaré `frozen` : il se
# lit et s'écrit en bloc).

# %%
carnet.cql(catalogue.LIRE_MODELE)
carnet.source(catalogue.lire_modele)
with carnet.requetes_cassandra(db):
    m = catalogue.lire_modele(db, "aquilon-moyen")
A.fiche([("modele_id", m.modele_id), ("fournisseur_id", m.fournisseur_id), ("version", m.version), ("statut", m.statut),
         ("taches  set<text>", m.taches), ("tarif  frozen<tarif>", f"{m.tarif.prix_entree} / {m.tarif.prix_sortie} {m.tarif.devise} par million de tokens"),
         ("secours  list<text>", m.secours), ("fenetre_contexte", m.fenetre_contexte), ("qualite", m.qualite)])

# %% [markdown]
# **Interprétation.** Une seule partition, une seule ligne : c'est la lecture la moins coûteuse que
# Cassandra sache faire. Le pilote, qui connaît la clé de partition de la requête préparée, l'envoie
# directement au nœud qui détient la ligne.
#
# ### Q2. Les modèles d'un fournisseur
#
# **Besoin.** Lister les modèles d'un fournisseur (écran d'administration, incident chez un fournisseur).
#
# **Modèle.** La table `modeles` ne sait pas répondre : `fournisseur_id` n'y est pas une clé. On tient
# donc une seconde table, `modeles_par_fournisseur`, dont la partition est le fournisseur. Elle ne
# recopie que les colonnes utiles à la liste (nom, statut, tâches, tarif).

# %%
carnet.cql(catalogue.MODELES_DU_FOURNISSEUR)
with carnet.requetes_cassandra(db):
    resultat = catalogue.modeles_du_fournisseur(db, "boree")
carnet.lignes(resultat, largeurs_max={"taches": 44})

# %% [markdown]
# **Interprétation.** Les lignes sortent triées par `modele_id`, la colonne de clustering. Le prix de
# cette table est une double écriture : tout changement de tarif, de statut ou de tâches doit
# être fait dans `modeles` *et* dans `modeles_par_fournisseur` (voir Q14). La table `modeles` reste la
# référence ; l'autre en est une copie partielle.
#
# ### Q3. Le profil associé à une clé d'API
#
# **Besoin.** À partir de la clé présentée par une application, retrouver l'application, son équipe,
# son quota et ses modèles autorisés. C'est la lecture faite à chaque appel quand le profil n'est pas
# dans le cache Redis (Cache-Aside).
#
# **Modèle.** Deux lectures par clé primaire : `cles_api` (par l'empreinte de la clé ; la clé en clair
# n'est jamais stockée), puis `applications`. Le profil de l'application porte deux SET
# (`modeles_autorises`, `etiquettes`) et une MAP (`preferences`).

# %%
carnet.cql(comptes.LIRE_CLE, comptes.LIRE_APPLICATION)
empreinte = empreinte_cle(cle_de_demonstration("sql-copilote"))
with carnet.requetes_cassandra(db):
    cle = comptes.lire_cle(db, empreinte)
    application = comptes.lire_application(db, cle.app_id)
A.fiche([("cles_api", f"application {cle.app_id} · équipe {cle.equipe_id} · statut {cle.statut} · libellé {cle.libelle}"),
         ("applications.quota_par_minute", application.quota_par_minute),
         ("modeles_autorises  set<text>", set(application.modeles_autorises)),
         ("preferences  map<text,text>", dict(application.preferences)),
         ("etiquettes  set<text>", set(application.etiquettes)),
         ("cles  set<text>", f"{len(application.cles)} empreinte(s) de clé rattachée(s)")])

# %% [markdown]
# **Interprétation.** Les collections conviennent ici parce qu'elles sont petites et lues en bloc
# avec la ligne : quelques modèles autorisés, quelques préférences. Le journal des appels, lui, ne
# pourrait pas être une collection de l'application : il grossit sans borne (voir Q5).
#
# ### Q4. Les applications d'une équipe

# %%
carnet.cql(comptes.APPLICATIONS_DE_L_EQUIPE)
with carnet.requetes_cassandra(db):
    resultat = comptes.applications_de_l_equipe(db, "recherche")
carnet.lignes(resultat)

# %% [markdown]
# ## 3. Le journal des appels
#
# ### Q5. Les derniers appels d'une application
#
# **Besoin.** Le développeur ouvre le tableau de bord de son application : il veut ses derniers
# appels, du plus récent au plus ancien.
#
# **Modèle.** Partition `(app_id, jour)`, clustering `appel_id DESC`.
#
# - `app_id` seul ferait une partition par application qui grossirait indéfiniment : l'application
#   la plus active du jeu de données passe environ 200 appels par jour, soit plus de 70 000 lignes
#   par an dans une seule partition, et bien davantage en production. Ajouter le jour à la clé de
#   partition borne chaque partition à une journée d'activité (découpage temporel du TD LinkSphere).
# - `appel_id` est un timeuuid : il identifie l'appel *et* contient son instant. Trier dessus,
#   c'est trier par date ; aucune colonne de date n'est nécessaire dans la clé.
# - `DESC` : la lecture des plus récents est une lecture du début de la partition, avec `LIMIT`.

# %%
carnet.cql(journal.APPELS_DE_L_APPLICATION)
carnet.source(journal.appels_de_l_application)
with carnet.requetes_cassandra(db):
    resultat = journal.appels_de_l_application(db, "assistant-support", JOUR, 8)
A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut, l.tokens_entree, l.tokens_sortie,
            l.cout, l.latence_ms] for l in resultat],
          ["instant (lu dans le timeuuid)", "modèle", "statut", "entrée", "sortie", "coût €", "durée ms"])
print(carnet.duree(lambda: journal.appels_de_l_application(db, "assistant-support", JOUR, 20)))

# %% [markdown]
# **Interprétation.** Les lignes arrivent déjà triées, sans `ORDER BY` : c'est l'ordre dans lequel
# elles sont rangées sur disque. Le temps de réponse ne dépend pas de la taille totale du journal,
# seulement de la partition lue (mesure reprise dans l'expérience 6).
#
# ### Q6. Les appels entre deux instants
#
# **Besoin.** « Que s'est-il passé entre 14 h et 14 h 10 ? » : inspecter un intervalle précis.
#
# **Modèle.** Même table. L'intervalle porte sur la colonne de clustering : on borne `appel_id` par
# le plus petit et le plus grand timeuuid possibles pour les deux instants.

# %%
carnet.cql(journal.APPELS_ENTRE)
carnet.source(journal.appels_entre)
debut = datetime(2026, 12, 11, 14, 0, tzinfo=timezone.utc)
with carnet.requetes_cassandra(db):
    resultat = journal.appels_entre(db, "assistant-support", debut, debut + timedelta(minutes=10))
A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut, l.cout] for l in resultat],
          ["instant", "modèle", "statut", "coût €"])

# %% [markdown]
# **Interprétation.** Une inégalité sur la colonne de clustering désigne une tranche contiguë de
# la partition : Cassandra se place au début de la tranche et lit jusqu'à la fin, sans rien filtrer.
#
# ### Q7. Les n derniers appels, quel que soit le jour
#
# **Besoin.** Les 15 derniers appels d'une application peu active, dont le dernier jour d'activité ne
# suffit pas.
#
# **Conséquence du découpage par jour.** Il n'existe pas de partition « tous les appels de
# l'application ». L'application doit remonter les jours un par un jusqu'à avoir assez de lignes.

# %%
carnet.source(journal.derniers_appels)
with carnet.requetes_cassandra(db):
    resultat = journal.derniers_appels(db, "prototype-vocal", 15, depuis=date(2026, 12, 7))
A.tableau([[instant_de(l.appel_id).strftime("%d/%m %H:%M"), l.modele_servi, l.statut] for l in resultat[:4] + resultat[-2:]],
          ["instant", "modèle", "statut"])
print(f"{len(resultat)} appels obtenus")

# %% [markdown]
# **Interprétation.** Plusieurs requêtes ont été nécessaires, une par jour remonté (elles sont
# listées ci-dessus). Le découpage borne la taille des partitions, mais une lecture qui traverse
# les jours coûte une requête par jour. Ça reste acceptable ici : la lecture courante est « les
# appels du jour » et on remonte rarement plus de quelques jours.
#
# ### Q8. Un appel précis, avec son texte et sa durée de vie
#
# **Besoin.** Un utilisateur signale une réponse étrange et fournit l'identifiant de l'appel.
#
# **Modèle.** `appels_par_id` contient tout le détail (paramètres en MAP, essais en LIST, texte du
# prompt et de la réponse). Le texte est écrit avec une durée de vie (`USING TTL`) : il disparaît
# après sept jours, les autres colonnes restent.

# %%
carnet.cql(journal.LIRE_APPEL, journal.ECRIRE_TEXTES, journal.DUREE_RESTANTE_DU_TEXTE)
recent = journal.appels_de_l_application(db, "analyse-contrats", JOUR, 1)[0]
ancien = journal.appels_de_l_application(db, "analyse-contrats", date(2026, 11, 20), 1)[0]
lignes = []
for libelle, appel_id in (("appel du 11 décembre", recent.appel_id), ("appel du 20 novembre", ancien.appel_id)):
    with carnet.requetes_cassandra(db, montrer=(libelle.endswith("décembre"))):
        l = journal.lire_appel(db, appel_id)
        reste = journal.duree_restante_du_texte(db, appel_id)
    lignes.append([libelle, l.statut, l.modele_servi, f"{l.tokens_entree} + {l.tokens_sortie}", l.cout,
                   (l.prompt or "(expiré)")[:19] + ("…" if l.prompt else ""), f"{reste} s" if reste else "—"])
A.tableau(lignes, ["appel", "statut", "modèle", "tokens", "coût €", "prompt", "ttl(prompt)"])
print("parametres (MAP) :", dict(l.parametres))
print("essais (LIST)    :", list(l.essais))

# %% [markdown]
# **Interprétation.** L'appel récent a encore son texte, avec le nombre de secondes qui lui restent
# (`ttl(prompt)`). L'appel du 20 novembre a été chargé sans texte, puisqu'il a plus de sept jours :
# les métadonnées (modèle, tokens, coût) sont toujours là : la durée de vie est posée sur les
# colonnes de texte seulement.
#
# ### Q9. Les appels en erreur d'un modèle
#
# **Besoin.** Pendant un incident, l'administrateur veut les erreurs d'un modèle pour la journée.
#
# **Modèle.** Dans `appels_par_modele_jour`, le statut est la première colonne de clustering.
# Les lignes d'un même statut sont donc voisines sur le disque : `statut = 'erreur'` désigne une
# tranche contiguë, lue sans parcourir les appels réussis.

# %%
carnet.cql(journal.APPELS_DU_MODELE_PAR_STATUT)
with carnet.requetes_cassandra(db):
    erreurs = journal.appels_du_modele(db, "ceres-pro", INCIDENT, "erreur", 500)
toutes = journal.appels_du_modele(db, "ceres-pro", INCIDENT, None, 5000)
A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.app_id, l.erreur] for l in erreurs[:6]],
          ["instant", "application", "erreur"], largeurs_max={"erreur": 62})
print(f"{len(erreurs)} lignes en erreur lues, sur {len(toutes)} appels du modèle ce jour-là.")
print("Heures des erreurs :", sorted({instant_de(l.appel_id).hour for l in erreurs}))

# %% [markdown]
# **Interprétation.** Le 3 décembre, le fournisseur *ceres* a un incident simulé de 13 h à 16 h : les
# erreurs tombent toutes dans ces heures. La requête n'a lu que les lignes en erreur, sans parcourir
# les appels réussis du modèle ce jour-là. L'ordre des colonnes de clustering a été choisi pour
# cette question ; pour une autre (« les appels du modèle entre 14 h et 15 h, tous statuts »), il
# faudrait une tranche par statut, ou une autre table.
#
# ### Q10. Les erreurs d'une application : index secondaire
#
# **Besoin.** Le développeur veut les appels en erreur de *son* application pour une journée.
#
# **Modèle.** `appels_par_application_jour` est triée par date, pas par statut. Plutôt qu'une
# quatrième copie du journal, on pose un index secondaire sur `statut`, et on ne l'interroge
# qu'avec la clé de partition fixée : l'index n'est alors consulté que dans une partition, sur
# un seul nœud.

# %%
print((Path.cwd().parent / "cql" / "04_index.cql").read_text(encoding="utf-8").strip().splitlines()[-1], "\n")
carnet.cql(journal.ERREURS_DE_L_APPLICATION)
with carnet.requetes_cassandra(db):
    resultat = journal.erreurs_de_l_application(db, "agent-conformite", INCIDENT)
A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut] for l in resultat],
          ["instant", "modèle demandé", "statut"])

# %% [markdown]
# **Interprétation.** L'index convient ici parce qu'il reste local à une partition bornée. Le cours
# en donne les limites : interrogé sans clé de partition, il oblige à consulter tous les nœuds,
# et une colonne à trois ou quatre valeurs comme `statut` désigne alors une part énorme de la table.
# La cellule suivante montre ce que Cassandra répond quand on oublie la clé de partition.

# %%
try:
    db.executer_brut("SELECT appel_id, app_id FROM appels_par_id WHERE app_id = 'assistant-support' LIMIT 5")
except InvalidRequest as erreur:
    import textwrap
    print("Requête refusée par Cassandra :")
    print(textwrap.fill(str(erreur), 98, initial_indent="  ", subsequent_indent="  "))

# %% [markdown]
# Cassandra refuse la requête et propose `ALLOW FILTERING`. Avec cette clause, elle l'exécuterait en
# parcourant toute la table pour ne garder que les lignes voulues : le temps de réponse
# dépendrait de la taille du journal, pas du résultat. Aucune requête métier du projet ne l'utilise ;
# l'expérience 6 mesure l'écart.
#
# ### Q11. Les étapes d'une session d'agent, dans l'ordre
#
# **Besoin.** Relire le déroulement d'une exécution d'agent : qui a parlé, dans quel ordre, avec quel
# modèle, pour quel coût.
#
# **Modèle.** Partition = la session ; clustering `appel_id ASC` : l'ordre chronologique. Une session
# compte quelques dizaines d'étapes : la partition reste petite par nature.

# %%
carnet.cql(journal.SESSIONS_DE_L_APPLICATION, journal.ETAPES_DE_LA_SESSION)
with carnet.requetes_cassandra(db):
    sessions = journal.sessions_de_l_application(db, "hemicycle", JOUR, 3)
    etapes = journal.etapes_de_la_session(db, sessions[0].session_id)
A.tableau([[str(s.session_id)[:8] + "…", s.objet, s.etapes, s.tokens, s.cout] for s in sessions],
          ["session", "objet", "étapes", "tokens", "coût €"], largeurs_max={"objet": 52})
A.tableau([[e.etape, instant_de(e.appel_id).strftime("%H:%M:%S"), e.acteur, e.modele_servi, e.statut, e.cout]
           for e in etapes[:5] + etapes[-2:]], ["étape", "instant", "acteur", "modèle", "statut", "coût €"])
print(f"{len(etapes)} étapes dans la partition de la session.")

# %% [markdown]
# **Interprétation.** Deux requêtes, deux partitions : la liste des sessions du jour (une ligne de
# résumé par session), puis les étapes de celle qu'on ouvre. Le résumé est une donnée dérivée
# (nombre d'étapes, tokens, coût cumulés) : la passerelle le réécrit à chaque étape, à partir de
# l'état de la session tenu dans Redis.
#
# ## 4. L'usage consolidé
#
# ### Q12. Dépense d'une équipe sur un mois, un jour, une application
#
# **Besoin.** Le responsable d'équipe suit sa dépense : total du mois, détail d'un jour, part d'une
# application.
#
# **Modèle.** Les supports du cours ne présentent ni agrégat de groupe ni colonne compteur. Le total
# est donc calculé par l'application (une passe sur la partition du jour de chaque application)
# et écrit dans `usage_par_equipe_mois`, une ligne par (jour, application, modèle). La partition
# `(equipe_id, mois)` contient au plus quelques milliers de lignes ; l'ordre de clustering
# `jour DESC, app_id, modele_id` fait de chaque question une tranche de la partition.

# %%
carnet.cql(journal.USAGE_DU_MOIS, journal.USAGE_DU_JOUR, journal.USAGE_ENTRE, journal.USAGE_DE_L_APPLICATION)
with carnet.requetes_cassandra(db):
    mois = journal.usage_de_l_equipe(db, "recherche", "2026-12")
    jour = journal.usage_de_l_equipe(db, "recherche", "2026-12", jour=JOUR)
    semaine = journal.usage_de_l_equipe(db, "recherche", "2026-12", debut=date(2026, 12, 1), fin=date(2026, 12, 7))
    application = journal.usage_de_l_application(db, "recherche", "2026-12", JOUR, "hemicycle")
A.tableau([
    ["décembre entier", len(mois), sum(l.appels for l in mois), sum(l.cout for l in mois)],
    ["le 11 décembre", len(jour), sum(l.appels for l in jour), sum(l.cout for l in jour)],
    ["du 1er au 7 décembre", len(semaine), sum(l.appels for l in semaine), sum(l.cout for l in semaine)],
    ["hemicycle, le 11 décembre", len(application), sum(l.appels for l in application), sum(l.cout for l in application)],
], ["question", "lignes lues", "appels", "coût €"])
carnet.lignes(application, ["jour", "app_id", "modele_id", "appels", "erreurs", "tokens_entree", "tokens_sortie", "cout"])

# %% [markdown]
# **Interprétation.** Les quatre questions lisent la même partition, de plus en plus étroitement :
# toute la partition, une tranche d'un jour, une plage de jours, une application d'un jour. La somme
# finale est faite côté application, sur quelques dizaines de lignes déjà agrégées, et non sur des
# milliers d'appels. Cette table est une donnée dérivée : si elle est perdue ou fausse, elle se
# recalcule entièrement à partir du journal (`./aiguilleur consolider`), et la recalculer deux fois
# donne le même résultat, puisque chaque ligne est réécrite sous la même clé primaire.
#
# ### Q13. Compter les appels d'une journée

# %%
carnet.cql(journal.COMPTER_APPELS)
with carnet.requetes_cassandra(db):
    n = journal.compter_appels(db, "assistant-support", JOUR)
print(f"{n} appels dans la partition (assistant-support, {JOUR}).")

# %% [markdown]
# **Interprétation.** `count(*)` est acceptable ici parce qu'il est restreint à une partition :
# Cassandra lit une journée d'une application, pas la table. Le même `count(*)` sans clause `WHERE`
# parcourrait tous les nœuds.
#
# ## 5. Écritures et mises à jour
#
# Les écritures de démonstration portent sur un modèle créé pour l'occasion, `demo-carnet`, supprimé
# à la fin du notebook.
#
# ### Q14. Insérer un fournisseur en JSON, un modèle dans deux tables

# %%
carnet.cql(catalogue.INSERER_FOURNISSEUR, catalogue.INSERER_MODELE, catalogue.INSERER_MODELE_PAR_FOURNISSEUR)
demo = Modele("demo-carnet", "demo", "Modèle de démonstration", "v1", "actif", {"dialogue", "resume"}, 32_000, 2048, 60,
              Tarif(Decimal("0.20"), Decimal("0.80")), ["eole-8"], datetime.now(timezone.utc))
with carnet.requetes_cassandra(db):
    catalogue.inserer_fournisseur(db, {"fournisseur_id": "demo", "nom": "Fournisseur de démonstration", "region": "eu-ouest",
                                       "statut": "actif", "site": "https://demo.example"})
    catalogue.enregistrer_modele(db, demo)
print(catalogue.lire_fournisseur(db, "demo"))

# %% [markdown]
# **Interprétation.** `INSERT … JSON` range chaque champ du document dans la colonne du même nom :
# pratique pour charger un catalogue fourni en JSON. Le modèle, lui, part dans ses deux tables.
# Cassandra ne vérifie pas l'existence préalable de la ligne : un `INSERT` sur une clé existante la
# remplace (*upsert*), donc les écritures du projet peuvent être rejouées sans risque.
#
# ### Q15. Modifier une collection sans la relire

# %%
carnet.cql(catalogue.AJOUTER_TACHES, catalogue.RETIRER_TACHES, catalogue.AJOUTER_SECOURS, catalogue.REMPLACER_SECOURS,
           comptes.DEFINIR_PREFERENCE, comptes.RETIRER_PREFERENCE)
etats = [("au départ", catalogue.lire_modele(db, "demo-carnet"))]
catalogue.ajouter_taches(db, demo, {"traduction", "dialogue"})           # « dialogue » y est déjà : ignoré
etats.append(("taches + {traduction, dialogue}", catalogue.lire_modele(db, "demo-carnet")))
catalogue.retirer_taches(db, demo, {"resume"})
etats.append(("taches - {resume}", catalogue.lire_modele(db, "demo-carnet")))
catalogue.ajouter_secours(db, "demo-carnet", "ceres-nano")
etats.append(("secours + [ceres-nano]", catalogue.lire_modele(db, "demo-carnet")))
catalogue.remplacer_secours(db, "demo-carnet", 0, "aquilon-petit")
etats.append(("secours[0] = aquilon-petit", catalogue.lire_modele(db, "demo-carnet")))
A.tableau([[libelle, m.taches, m.secours] for libelle, m in etats], ["opération", "taches (SET)", "secours (LIST)"])

comptes.definir_preference(db, "sql-copilote", "langue", "fr")
avec = dict(comptes.lire_application(db, "sql-copilote").preferences)
comptes.retirer_preference(db, "sql-copilote", "langue")
print("preferences (MAP) après ajout de langue=fr :", avec)
print("preferences (MAP) après retrait :", dict(comptes.lire_application(db, "sql-copilote").preferences))

# %% [markdown]
# **Interprétation.** Ajouter à un SET, retirer d'un SET, ajouter en fin de LIST ou modifier une
# entrée de MAP se font sans lecture préalable : le serveur fusionne. Le SET ignore les doublons.
# Seul le remplacement d'un élément de LIST par son rang (`secours[0]`) oblige Cassandra à lire la
# liste avant d'écrire, ce qui en fait l'opération de collection la plus coûteuse ; on ne l'emploie
# que sur une liste de deux ou trois modèles de repli.
#
# ### Q16. Changer un tarif : `USING TIMESTAMP` et `writetime()`
#
# **Besoin.** Un nouveau tarif entre en vigueur à une date d'effet. Deux changements peuvent arriver
# dans le désordre (un correctif tardif portant une date d'effet antérieure).
#
# **Modèle.** L'écriture porte la date d'effet comme horodatage. Cassandra résout les écritures
# concurrentes par l'horodatage le plus récent : le tarif en vigueur est celui dont la date d'effet
# est la plus tardive, quel que soit l'ordre d'arrivée. `writetime(tarif)` relit cette date.

# %%
carnet.cql(catalogue.CHANGER_TARIF, catalogue.DATE_DU_TARIF)
carnet.source(catalogue.changer_tarif)
maintenant = datetime.now(timezone.utc)
lignes = []
catalogue.changer_tarif(db, demo, Tarif(Decimal("0.30"), Decimal("1.00")), effet=maintenant + timedelta(seconds=2))
tarif, ecrit = catalogue.date_du_tarif(db, "demo-carnet")
lignes.append(["tarif 0,30 / 1,00 daté de maintenant + 2 s", f"{tarif.prix_entree} / {tarif.prix_sortie}", ecrit.strftime("%H:%M:%S")])
catalogue.changer_tarif(db, demo, Tarif(Decimal("0.99"), Decimal("9.99")), effet=maintenant - timedelta(hours=1))
tarif, ecrit = catalogue.date_du_tarif(db, "demo-carnet")
lignes.append(["puis tarif 0,99 / 9,99 daté d'il y a une heure", f"{tarif.prix_entree} / {tarif.prix_sortie}", ecrit.strftime("%H:%M:%S")])
A.tableau(lignes, ["écriture (dans cet ordre)", "tarif lu ensuite", "writetime(tarif)"])

# %% [markdown]
# **Interprétation.** La seconde écriture est arrivée après la première, mais avec un horodatage plus
# ancien : elle est ignorée. C'est le mécanisme « la dernière écriture l'emporte » du cours,
# utilisé ici volontairement. Le coût des appels déjà consignés ne change pas : il a été calculé et
# écrit dans chaque ligne du journal au moment de l'appel.
#
# ### Q17. Durée de vie : l'intention d'un appel
#
# **Besoin.** Avant de solliciter un fournisseur, la passerelle écrit une ligne « en_cours » dans
# `appels_par_id`. Si elle s'arrête avant de consigner l'issue et que personne ne répare, cette ligne
# ne doit pas rester éternellement.

# %%
carnet.cql(journal.OUVRIR_APPEL)
essai = Appel(nouvel_identifiant(), "assistant-support", "support", "en_cours", modele_demande="demo-carnet",
              cout_estime=Decimal("0.001"))
with carnet.requetes_cassandra(db):
    journal.ouvrir_appel(db, essai, 3)                  # trois secondes pour la démonstration (24 h en réalité)
import time
print("tout de suite  :", journal.lire_appel(db, essai.appel_id).statut)
time.sleep(4)
print("4 s plus tard  :", journal.lire_appel(db, essai.appel_id))

# %% [markdown]
# **Interprétation.** La ligne entière a disparu à l'échéance : ici la durée de vie est posée par
# l'`INSERT`, donc sur toutes les colonnes. Quand la passerelle consigne l'issue, elle réécrit la
# ligne sans durée de vie : elle devient permanente. Une donnée expirée laisse un marqueur de
# suppression (*tombstone*) jusqu'à la compaction suivante ; c'est une raison de plus pour borner les
# partitions du journal par jour.
#
# ### Q18. Faire évoluer le schéma
#
# La colonne `etiquettes` a été ajoutée à `applications` après coup (`cql/05_evolution.cql`). Les
# lignes existantes ne sont pas réécrites : la colonne y vaut simplement `null`.

# %%
print((Path.cwd().parent / "cql" / "05_evolution.cql").read_text(encoding="utf-8").strip().splitlines()[-1])

# %% [markdown]
# ### Q19. Supprimer : le prix de la dénormalisation
#
# **Besoin.** Effacer les données d'une application pour une journée.
#
# Chaque appel existe dans quatre tables. Trois d'entre elles ne sont pas rangées par application :
# il faut d'abord lire la partition du jour pour connaître les identifiants, puis supprimer
# chaque copie par sa clé, et supprimer la partition en dernier (tant qu'elle existe, l'opération
# peut être reprise).

# %%
carnet.source(journal.supprimer_journee)

# %% [markdown]
# Le scénario S11 (notebook 3) exécute cet effacement et compte les lignes avant et après, dans les
# deux bases.
#
# ## 6. Où vont les données : `token()`
#
# Cassandra place chaque partition sur l'anneau d'après le *token* de sa clé de partition (fonction
# de hachage Murmur3). La fonction `token()` l'affiche.

# %%
resultat = db.executer_brut("SELECT token(app_id, jour) AS jeton, app_id, jour FROM appels_par_application_jour "
                            "WHERE app_id = 'assistant-support' AND jour = '2026-12-11' LIMIT 1").one()
print(f"token(('assistant-support', 2026-12-11)) = {resultat.jeton}")
for jour in ("2026-12-10", "2026-12-09"):
    l = db.executer_brut(f"SELECT token(app_id, jour) AS jeton FROM appels_par_application_jour "
                         f"WHERE app_id = 'assistant-support' AND jour = '{jour}' LIMIT 1").one()
    print(f"token(('assistant-support', {jour})) = {l.jeton}")

# %% [markdown]
# **Interprétation.** Deux jours consécutifs de la même application ont des tokens sans rapport :
# sur un cluster de plusieurs nœuds, ils seraient confiés à des nœuds différents. Le découpage par
# jour répartit donc aussi la charge d'une application très active sur tout l'anneau. L'étude
# distribuée (`./aiguilleur etude D1`) le vérifie sur une grappe de trois nœuds.

# %%
catalogue.supprimer_modele(db, demo)
db.executer_brut("DELETE FROM fournisseurs WHERE fournisseur_id = 'demo'")
print("Modèle et fournisseur de démonstration supprimés :", catalogue.lire_modele(db, "demo-carnet"))
ctx.fermer()
