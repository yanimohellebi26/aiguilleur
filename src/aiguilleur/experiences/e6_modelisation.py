"""Expérience 6 — Impact de la modélisation Cassandra : une table par requête, et ce que cela coûte.

Questions.
  a) Le journal est écrit dans une table par besoin de lecture. Que coûterait le même besoin sans
     table dédiée : avec l'index secondaire, avec ALLOW FILTERING, ou en filtrant dans l'application ?
  b) La dépense d'une équipe est-elle mieux recalculée à partir du journal, ou lue dans la table
     d'usage consolidé par l'application ?
  c) Qu'apporte le découpage des partitions par jour, et que coûte-t-il ?
  d) Que coûte la duplication, à l'écriture et à la suppression ?

Protocole.
  Trois journaux générés avec la même graine sont chargés dans trois keyspaces créés pour
  l'occasion : « petit » (4 jours), « moyen » (30 jours) et « grand » (60 jours, trafic × 2,5).
  a) Besoin : « les appels en erreur d'un modèle, un jour donné ». Le couple (modèle, jour) retenu
     est celui qui compte le plus d'erreurs. Cinq façons, 30 mesures chacune :
       table dédiée               appels_par_modele_jour : une partition, un intervalle contigu ;
       index secondaire           index sur statut de appels_par_application_jour, interrogé sans
                                  clé de partition ; modèle et jour filtrés dans l'application ;
       filtrage (jour, modèle)    ALLOW FILTERING sur le jour et le modèle ; statut filtré dans
                                  l'application ;
       filtrage (modèle)          ALLOW FILTERING sur le modèle seul ; jour et statut filtrés dans
                                  l'application ;
       partitions du jour         la partition du jour de chacune des 16 applications, filtrée dans
                                  l'application.
     Pour chaque façon, le nombre de lignes que Cassandra lit réellement est relevé dans la trace de
     la requête (TRACING n'est pas une notion du cours : il sert ici d'instrument de mesure).
     L'index est aussi interrogé pour une valeur fréquente (statut « ok »), sur le journal moyen.
  b) Dépense de l'équipe « recherche » en décembre, par les deux sources, 30 mesures chacune.
  c) Sur le grand journal : taille des partitions avec et sans le jour dans la clé de partition ;
     une table sans le jour est construite pour deux applications (la plus active, la moins
     active) et les lectures courantes y sont comparées, 30 mesures chacune.
  d) Sur le petit journal : 200 consignations d'un appel (toutes les tables) contre 200 insertions
     dans une seule table ; effacement de six journées d'application, copie par copie.

Limites. Un seul nœud, facteur de réplication 1, client sur la même machine : un parcours de table
qui interrogerait tous les nœuds d'une grappe ne coûte ici qu'une lecture locale. Les données
viennent d'être écrites : une partie est encore en mémoire, et aucune suppression n'a laissé de
marqueurs à enjamber. Les durées incluent le décodage des lignes par le client Python.
"""

from __future__ import annotations

import re
import statistics
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from cassandra.util import max_uuid_from_time, min_uuid_from_time

from .. import affichage as A
from ..cassandra_db import comptes, en_date, journal
from ..connexions import Contexte
from ..domaine import OK, Appel, nouvel_identifiant
from ..services import consultation
from ..simulation.generateur import DATE_DE_REFERENCE
from . import figures as F
from .banc import fermer_banc, ouvrir_banc
from .mesures import chronometrer, ecrire_csv, milliers, ms, resume

TITRE = "Impact de la modélisation"
TAILLES = ("petit", "moyen", "grand")
EQUIPE = "recherche"

COLONNES = "app_id, jour, appel_id, modele_servi, statut, cout, latence_ms"
PAR_INDEX = f"SELECT {COLONNES} FROM appels_par_application_jour WHERE statut = ?"
PAR_FILTRAGE = f"SELECT {COLONNES} FROM appels_par_application_jour WHERE jour = ? AND modele_servi = ? ALLOW FILTERING"
PAR_FILTRAGE_DU_MODELE = f"SELECT {COLONNES} FROM appels_par_application_jour WHERE modele_servi = ? ALLOW FILTERING"
PARTITION = f"SELECT {COLONNES} FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"

TABLE_SANS_JOUR = """
    CREATE TABLE IF NOT EXISTS appels_par_application_sans_jour (
        app_id text, appel_id timeuuid, session_id timeuuid, modele_servi text, statut text,
        tokens_entree int, tokens_sortie int, cout decimal, latence_ms int,
        PRIMARY KEY ((app_id), appel_id)
    ) WITH CLUSTERING ORDER BY (appel_id DESC)"""
INSERER_SANS_JOUR = """
    INSERT INTO appels_par_application_sans_jour (app_id, appel_id, session_id, modele_servi, statut,
                                                  tokens_entree, tokens_sortie, cout, latence_ms)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"""
COPIER = f"SELECT app_id, {journal.COLONNES_APPLICATION} FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"
DERNIERS_SANS_JOUR = f"SELECT {journal.COLONNES_APPLICATION} FROM appels_par_application_sans_jour WHERE app_id = ? LIMIT ?"
JOURNEE_SANS_JOUR = f"""
    SELECT {journal.COLONNES_APPLICATION} FROM appels_par_application_sans_jour
    WHERE app_id = ? AND appel_id >= ? AND appel_id <= ?"""
SUPPRIMER_PARTITION = "DELETE FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"

FACONS = ("table dédiée", "index secondaire", "filtrage (jour, modèle)", "filtrage (modèle)", "partitions du jour")
LIGNES_LUES = re.compile(r"Read (\d+) live rows")


def lignes_lues(db, cql: str, parametres: list) -> int:
    """Nombre de lignes que Cassandra lit pour servir une requête, d'après sa trace (toutes pages confondues)."""
    resultat = db.session.execute(db.preparer(cql).bind(parametres), trace=True)
    for _ in resultat:
        pass
    return sum(int(n) for trace in resultat.get_all_query_traces(max_wait_sec_per=15) for e in trace.events
               for n in LIGNES_LUES.findall(e.description))


# --- a) le même besoin, quatre façons ----------------------------------------------------------------

def par_table_dediee(db, modele: str, jour: date, statut: str) -> set:
    return {l.appel_id for l in journal.appels_du_modele(db, modele, jour, statut, limite=1_000_000)}


def par_index(db, modele: str, jour: date, statut: str) -> set:
    return {l.appel_id for l in db.executer(PAR_INDEX, [statut]) if l.modele_servi == modele and en_date(l.jour) == jour}


def par_filtrage(db, modele: str, jour: date, statut: str) -> set:
    return {l.appel_id for l in db.executer(PAR_FILTRAGE, [jour, modele]) if l.statut == statut}


def par_filtrage_du_modele(db, modele: str, jour: date, statut: str) -> set:
    return {l.appel_id for l in db.executer(PAR_FILTRAGE_DU_MODELE, [modele]) if l.statut == statut and en_date(l.jour) == jour}


def par_partitions(db, applications: list[str], modele: str, jour: date, statut: str) -> set:
    return {l.appel_id for application in applications for l in db.executer(PARTITION, [application, jour])
            if l.modele_servi == modele and l.statut == statut}


def erreurs_d_un_modele(c: Contexte, taille: str, lignes_du_journal: int) -> tuple[list[dict], tuple[str, date]]:
    db = c.db
    applications = [a.app_id for e in comptes.lister_equipes(db) for a in comptes.applications_de_l_equipe(db, e.equipe_id)]
    erreurs = list(db.executer(PAR_INDEX, ["erreur"]))
    (modele, jour), _ = max(Counter((l.modele_servi, en_date(l.jour)) for l in erreurs).items(),
                            key=lambda couple: (couple[1], couple[0][1], couple[0][0]))
    fonctions = {
        "table dédiée": lambda: par_table_dediee(db, modele, jour, "erreur"),
        "index secondaire": lambda: par_index(db, modele, jour, "erreur"),
        "filtrage (jour, modèle)": lambda: par_filtrage(db, modele, jour, "erreur"),
        "filtrage (modèle)": lambda: par_filtrage_du_modele(db, modele, jour, "erreur"),
        "partitions du jour": lambda: par_partitions(db, applications, modele, jour, "erreur"),
    }
    lues = {
        "table dédiée": lignes_lues(db, journal.APPELS_DU_MODELE_PAR_STATUT, [modele, jour, "erreur", 1_000_000]),
        "index secondaire": lignes_lues(db, PAR_INDEX, ["erreur"]),
        "filtrage (jour, modèle)": lignes_lues(db, PAR_FILTRAGE, [jour, modele]),
        "filtrage (modèle)": lignes_lues(db, PAR_FILTRAGE_DU_MODELE, [modele]),
        "partitions du jour": sum(lignes_lues(db, PARTITION, [a, jour]) for a in applications),
    }
    reference = fonctions["table dédiée"]()
    lignes = []
    for facon, fonction in fonctions.items():
        identique = fonction() == reference
        lignes.append({"journal": taille, "lignes_du_journal": lignes_du_journal, "facon": facon,
                       "requetes": len(applications) if facon == "partitions du jour" else 1,
                       "lignes_lues_par_cassandra": lues[facon], "lignes_rendues": len(reference),
                       "reponse_identique": "oui" if identique else "NON", **resume(chronometrer(fonction, 30, 3))})
    return lignes, (modele, jour)


def selectivite_de_l_index(c: Contexte, modele: str, jour: date) -> list[dict]:
    db, lignes = c.db, []
    for statut in ("erreur", "ok"):
        rendues = len(par_table_dediee(db, modele, jour, statut))
        lues = {"table dédiée": lignes_lues(db, journal.APPELS_DU_MODELE_PAR_STATUT, [modele, jour, statut, 1_000_000]),
                "index secondaire": lignes_lues(db, PAR_INDEX, [statut])}
        for facon, fonction in (("table dédiée", lambda: par_table_dediee(db, modele, jour, statut)),
                                ("index secondaire", lambda: par_index(db, modele, jour, statut))):
            lignes.append({"statut_cherche": statut, "facon": facon, "lignes_lues_par_cassandra": lues[facon],
                           "lignes_rendues": rendues, **resume(chronometrer(fonction, 30, 3))})
    return lignes


# --- b) dépense d'une équipe -----------------------------------------------------------------------

def depense(c: Contexte, taille: str, mois: str, jusqu_a: date) -> dict:
    db = c.db
    applications = [a.app_id for a in comptes.applications_de_l_equipe(db, EQUIPE)]
    jours = consultation.jours_du_mois(mois, jusqu_a)
    lignes_lues = sum(journal.compter_appels(db, a, j) for a in applications for j in jours)
    par_journal = consultation.depense_du_mois(c, EQUIPE, mois, jusqu_a, "journal")
    par_usage = consultation.depense_du_mois(c, EQUIPE, mois, jusqu_a, "usage")
    t_journal = resume(chronometrer(lambda: consultation.depense_du_mois(c, EQUIPE, mois, jusqu_a, "journal"), 30, 3))
    t_usage = resume(chronometrer(lambda: consultation.depense_du_mois(c, EQUIPE, mois, jusqu_a, "usage"), 30, 3))
    return {"journal": taille, "mois": mois, "jours": len(jours), "partitions_lues_dans_le_journal": len(applications) * len(jours),
            "lignes_lues_dans_le_journal": lignes_lues, "lignes_lues_dans_l_usage": len(journal.usage_de_l_equipe(db, EQUIPE, mois)),
            "meme_total": "oui" if par_journal == par_usage else "NON", "depense_micros": par_journal,
            "journal_mediane_ms": t_journal["mediane_ms"], "journal_p95_ms": t_journal["p95_ms"],
            "usage_mediane_ms": t_usage["mediane_ms"], "usage_p95_ms": t_usage["p95_ms"], "mesures": t_journal["n"]}


# --- c) découpage des partitions par jour --------------------------------------------------------------

def decoupage(c: Contexte) -> tuple[list[dict], list[dict]]:
    db = c.db
    applications = [a.app_id for e in comptes.lister_equipes(db) for a in comptes.applications_de_l_equipe(db, e.equipe_id)]
    jours = [DATE_DE_REFERENCE - timedelta(days=i) for i in range(59, -1, -1)]
    par_jour = {(a, j): journal.compter_appels(db, a, j) for a in applications for j in jours}
    par_application = {a: sum(par_jour[a, j] for j in jours) for a in applications}
    pleines = [n for n in par_jour.values() if n]
    tailles = [
        {"cle_de_partition": "(app_id, jour)", "partitions": len(pleines), "lignes_mediane": statistics.median(pleines),
         "lignes_max": max(pleines), "croissance": "bornée : une journée de trafic"},
        {"cle_de_partition": "(app_id)", "partitions": len(par_application),
         "lignes_mediane": statistics.median(par_application.values()), "lignes_max": max(par_application.values()),
         "croissance": f"sans borne : + {milliers(round(max(par_application.values()) / len(jours)))} lignes par jour"},
    ]

    active = max(par_application, key=par_application.get)
    calme = min((a for a in applications if par_application[a]), key=par_application.get)
    db.executer_brut(TABLE_SANS_JOUR)
    for application in (active, calme):
        copie = [[l.app_id, l.appel_id, l.session_id, l.modele_servi, l.statut, l.tokens_entree, l.tokens_sortie, l.cout,
                  l.latence_ms] for j in jours for l in db.executer(COPIER, [application, j])]
        db.executer_en_nombre(INSERER_SANS_JOUR, copie)

    veille = DATE_DE_REFERENCE - timedelta(days=1)
    debut = datetime(veille.year, veille.month, veille.day, tzinfo=timezone.utc)
    bornes = [min_uuid_from_time(debut.timestamp()), max_uuid_from_time((debut + timedelta(days=1)).timestamp() - 0.001)]
    jours_remontes = 0
    reste, jour = 20, DATE_DE_REFERENCE
    while reste > 0 and jours_remontes < 60:
        reste -= par_jour.get((calme, jour), 0)
        jours_remontes += 1
        jour -= timedelta(days=1)
    lectures = [
        (f"20 derniers appels de {active}", "1 partition", lambda: journal.appels_de_l_application(db, active, DATE_DE_REFERENCE, 20),
         "1 partition", lambda: list(db.executer(DERNIERS_SANS_JOUR, [active, 20]))),
        (f"journée de la veille de {active} ({par_jour[active, veille]} appels)", "1 partition entière",
         lambda: list(db.executer(journal.JOURNEE_DE_L_APPLICATION, [active, veille])),
         "1 intervalle", lambda: list(db.executer(JOURNEE_SANS_JOUR, [active] + bornes))),
        (f"20 derniers appels de {calme}", f"{jours_remontes} partitions",
         lambda: journal.derniers_appels(db, calme, 20, depuis=DATE_DE_REFERENCE, jours_max=60),
         "1 partition", lambda: list(db.executer(DERNIERS_SANS_JOUR, [calme, 20]))),
    ]
    mesures = []
    for besoin, acces_jour, avec_jour, acces_sans, sans_jour in lectures:
        assert len(avec_jour()) == len(sans_jour()), besoin
        a, b = resume(chronometrer(avec_jour, 30, 3)), resume(chronometrer(sans_jour, 30, 3))
        mesures.append({"besoin": besoin, "lignes_rendues": len(avec_jour()), "avec_le_jour_acces": acces_jour,
                        "avec_le_jour_mediane_ms": a["mediane_ms"], "avec_le_jour_p95_ms": a["p95_ms"],
                        "sans_le_jour_acces": acces_sans, "sans_le_jour_mediane_ms": b["mediane_ms"],
                        "sans_le_jour_p95_ms": b["p95_ms"], "mesures": a["n"]})
    return tailles, mesures


# --- d) coût de la duplication -----------------------------------------------------------------------

def duplication(c: Contexte) -> tuple[list[dict], list[dict]]:
    db = c.db

    def appel() -> Appel:
        return Appel(nouvel_identifiant(), "assistant-support", "support", OK, modele_demande="aquilon-moyen",
                     modele_servi="aquilon-moyen", fournisseur_id="aquilon", tokens_entree=900, tokens_sortie=200,
                     cout=Decimal("0.000680"), cout_estime=Decimal("0.001000"), latence_ms=800,
                     prompt="Comment obtenir un duplicata de facture ?", reponse="Voici la marche à suivre.")

    avant = db.nb_requetes
    journal.clore_appel(db, appel(), 3600)
    ecritures_par_appel = db.nb_requetes - avant
    toutes = chronometrer(lambda: journal.clore_appel(db, appel(), 3600), 200, 10)
    une = chronometrer(lambda: db.executer(journal.INSERER_PAR_APPLICATION, journal.parametres_par_application(appel())), 200, 10)
    ecritures = [
        {"ecriture": "une seule table (appels_par_application_jour)", "requetes": 1, **resume(une)},
        {"ecriture": "toutes les tables du journal (clore_appel)", "requetes": ecritures_par_appel, **resume(toutes)},
    ]

    jours = [DATE_DE_REFERENCE - timedelta(days=i) for i in (3, 2)]
    equipes = {a.app_id: e.equipe_id for e in comptes.lister_equipes(db) for a in comptes.applications_de_l_equipe(db, e.equipe_id)}
    actives = sorted(equipes, key=lambda a: (-min(journal.compter_appels(db, a, j) for j in jours), a))[:3]
    suppressions = []
    for application in actives:
        equipe = equipes[application]
        for jour, complete in zip(jours, (True, False)):
            appels = journal.compter_appels(db, application, jour)
            avant, debut = db.nb_requetes, time.perf_counter()
            if complete:
                journal.supprimer_journee(db, application, equipe, jour)
            else:
                db.executer(SUPPRIMER_PARTITION, [application, jour])
            suppressions.append({"effacement": "toutes les copies (supprimer_journee)" if complete else "la partition seule",
                                 "application": application, "jour": jour.isoformat(), "appels": appels,
                                 "requetes": db.nb_requetes - avant, "duree_ms": round((time.perf_counter() - debut) * 1000, 2)})
    return ecritures, suppressions


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 6. {TITRE}")
    besoin, depenses, selectivite, tailles, lectures, ecritures, suppressions, volumes = [], [], [], [], [], [], [], []
    for taille in TAILLES:
        debut = time.perf_counter()
        c = ouvrir_banc(taille, keyspace=f"aiguilleur_exp_e6_{taille}", redis=False)
        try:
            lignes_du_journal = c.bilan_du_chargement["appels_par_application_jour"]
            volumes.append({"journal": taille, "appels": lignes_du_journal, "chargement_s": round(time.perf_counter() - debut, 1)})
            A.note(f"Journal « {taille} » : {milliers(lignes_du_journal)} appels chargés dans le keyspace "
                   f"{c.config.keyspace} en {time.perf_counter() - debut:.0f} s.")
            mesures, (modele, jour) = erreurs_d_un_modele(c, taille, lignes_du_journal)
            besoin += [{**m, "modele": modele, "jour": jour.isoformat()} for m in mesures]
            depenses.append(depense(c, taille, "2026-12", DATE_DE_REFERENCE))
            if taille == "moyen":
                selectivite = selectivite_de_l_index(c, modele, jour)
            if taille == "grand":
                depenses.append(depense(c, taille, "2026-11", date(2026, 11, 30)))
                tailles, lectures = decoupage(c)
            if taille == "petit":
                ecritures, suppressions = duplication(c)
        finally:
            fermer_banc(c, redis=False)

    A.sous_titre("a) Les appels en erreur d'un modèle, un jour donné : cinq façons")

    def mesure(taille: str, facon: str) -> dict:
        return next(m for m in besoin if (m["journal"], m["facon"]) == (taille, facon))

    colonnes = ["façon"] + [f"{t} ({milliers(mesure(t, FACONS[0])['lignes_du_journal'])} appels)" for t in TAILLES]
    A.note("Durée médiane en ms (95e centile entre parenthèses) :")
    A.tableau([[f] + [f"{ms(mesure(t, f)['mediane_ms'])[:-3]} ({ms(mesure(t, f)['p95_ms'])[:-3]})" for t in TAILLES]
               for f in FACONS], colonnes)
    A.note("Lignes lues par Cassandra pour rendre la réponse (d'après la trace de la requête) :")
    A.tableau([[f] + [milliers(mesure(t, f)["lignes_lues_par_cassandra"]) for t in TAILLES] for f in FACONS]
              + [["erreurs rendues"] + [mesure(t, FACONS[0])["lignes_rendues"] for t in TAILLES]], colonnes)
    differents = [m for m in besoin if m["reponse_identique"] != "oui"]
    A.note(f"Réponses comparées à celle de la table dédiée : {len(besoin) - len(differents)} identiques sur {len(besoin)}.")
    A.note("L'index secondaire, selon la fréquence de la valeur cherchée (journal moyen, même modèle, même jour) :")
    A.tableau([[s["statut_cherche"], s["facon"], milliers(s["lignes_lues_par_cassandra"]), s["lignes_rendues"], ms(s["mediane_ms"]),
                ms(s["p95_ms"])] for s in selectivite],
              ["statut cherché", "façon", "lignes lues", "lignes rendues", "médiane", "95e centile"])

    A.sous_titre(f"b) Dépense de l'équipe « {EQUIPE} » sur un mois : journal ou usage consolidé")
    A.tableau([[d["journal"], d["mois"], d["jours"], d["partitions_lues_dans_le_journal"], milliers(d["lignes_lues_dans_le_journal"]),
                ms(d["journal_mediane_ms"]), d["lignes_lues_dans_l_usage"], ms(d["usage_mediane_ms"])] for d in depenses],
              ["journal", "mois", "jours", "partitions", "lignes", "par le journal", "lignes d'usage", "par l'usage"])
    memes = sum(d["meme_total"] == "oui" for d in depenses)
    A.note(f"partitions, lignes : ce que le calcul par le journal doit lire (une partition par application et par jour) · "
           f"lignes d'usage : ce que lit le calcul par la table consolidée (une seule partition) · les deux calculs "
           f"donnent le même total dans {memes} cas sur {len(depenses)}.")

    A.sous_titre("c) Découpage par jour (grand journal, 60 jours)")
    A.tableau([[t["cle_de_partition"], t["partitions"], milliers(round(t["lignes_mediane"])), milliers(t["lignes_max"]), t["croissance"]]
               for t in tailles], ["clé de partition", "partitions", "lignes (médiane)", "lignes (max)", "croissance d'une partition"])
    A.tableau([[l["besoin"], l["avec_le_jour_acces"], ms(l["avec_le_jour_mediane_ms"]), l["sans_le_jour_acces"],
                ms(l["sans_le_jour_mediane_ms"])] for l in lectures],
              ["besoin", "avec (app_id, jour)", "médiane", "avec (app_id)", "médiane"], largeurs_max={"besoin": 36})

    A.sous_titre("d) Coût de la duplication (petit journal)")
    A.tableau([[e["ecriture"], e["requetes"], e["n"], ms(e["mediane_ms"]), ms(e["p95_ms"])] for e in ecritures],
              ["consigner un appel", "requêtes", "mesures", "médiane", "95e centile"])
    A.tableau([[s["effacement"], s["application"], s["jour"], s["appels"], s["requetes"], ms(s["duree_ms"])] for s in suppressions],
              ["effacer une journée", "application", "jour", "appels", "requêtes", "durée"])
    A.note("« La partition seule » : ce que coûterait l'effacement si chaque appel n'était écrit qu'une fois. Ici, il "
           "laisserait les copies des autres tables orphelines.")

    fig, ax = F.figure("Les erreurs d'un modèle un jour donné : cinq façons de les lire",
                       "Durée médiane de 30 lectures (ms, échelle logarithmique), pour trois tailles de journal",
                       hauteur=4.0, marges=(0.05, 0.12, 0.84, 0.62), log_x=True)
    noms_des_series = {t: f"{t} : {milliers(mesure(t, FACONS[0])['lignes_du_journal'])} appels" for t in TAILLES}
    F.points_par_ligne(ax, list(FACONS), {noms_des_series[t]: [mesure(t, f)["mediane_ms"] for f in FACONS] for t in TAILLES},
                       etiqueter=noms_des_series["grand"], format_valeur=ms)
    ax.set_xlabel("durée médiane (ms)", fontsize=8.5)
    F.axes_francais(ax, y=False)
    figure_1 = F.enregistrer(fig, "e6_erreurs_d_un_modele")

    fig, ax = F.figure(f"Dépense mensuelle de l'équipe « {EQUIPE} » : deux façons de la calculer",
                       "Durée médiane de 30 calculs (ms)", marges=(0.09, 0.15, 0.87, 0.58))
    F.colonnes_groupees(ax, [f"{d['journal']}, {d['mois'][5:]}/{d['mois'][:4]}\n{d['jours']} jours" for d in depenses],
                        {"journal des appels": [d["journal_mediane_ms"] for d in depenses],
                         "table d'usage consolidé": [d["usage_mediane_ms"] for d in depenses]})
    F.axes_francais(ax, x=False)
    figure_2 = F.enregistrer(fig, "e6_depense_du_mois")

    return {"tables": {"e6_volumes": ecrire_csv("e6_volumes", volumes), "e6_erreurs_d_un_modele": ecrire_csv("e6_erreurs_d_un_modele", besoin),
                       "e6_selectivite_de_l_index": ecrire_csv("e6_selectivite_de_l_index", selectivite),
                       "e6_depense_du_mois": ecrire_csv("e6_depense_du_mois", depenses),
                       "e6_taille_des_partitions": ecrire_csv("e6_taille_des_partitions", tailles),
                       "e6_lectures_selon_decoupage": ecrire_csv("e6_lectures_selon_decoupage", lectures),
                       "e6_ecritures": ecrire_csv("e6_ecritures", ecritures), "e6_suppressions": ecrire_csv("e6_suppressions", suppressions)},
            "figures": [figure_1, figure_2], "besoin": besoin, "depenses": depenses, "tailles": tailles, "lectures": lectures,
            "ecritures": ecritures, "suppressions": suppressions, "selectivite": selectivite, "volumes": volumes}
