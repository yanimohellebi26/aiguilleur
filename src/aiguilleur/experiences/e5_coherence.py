"""Expérience 5 — Cohérence entre Cassandra et Redis : arrêts au milieu d'un appel, clé révoquée.

Questions.
  a) Un appel écrit dans les deux bases, sans transaction commune. Si la passerelle s'arrête entre
     deux écritures, de combien les bases divergent-elles, l'écart est-il visible, et la
     réconciliation le referme-t-elle entièrement ? À quel prix ?
  b) Le profil d'une clé d'API est une copie, gardée dans Redis pendant une durée limitée. Si la
     révocation n'atteint pas Redis, combien de temps la clé reste-t-elle acceptée, et que coûte
     une durée de vie plus courte ?

Protocole.
  a) Pour chacun des cinq points d'arrêt du traitement, 30 appels sont interrompus à ce point.
     On relève, après l'arrêt puis après la réconciliation : les réservations en suspens (marqueurs
     Redis), le budget engagé dans Redis, la dépense consignée dans Cassandra, l'état des lignes
     du journal. Les fournisseurs simulés retiennent ce qu'ils auraient facturé, ce qui permet de
     comparer le coût retenu par la réconciliation au coût réellement dû.
  b) Durée de vie du profil de 1, 2, 4 puis 8 s ; cinq clés par durée, en parallèle.
     Régime établi : la clé est utilisée toutes les 50 ms pendant 16 s ; on compte les lectures du
     profil qui vont jusqu'à Cassandra. Révocation : le profil vient d'être mis en cache (pire
     cas), la clé est révoquée dans Cassandra et l'effacement du cache n'a pas lieu ; un appel est
     envoyé toutes les 50 ms jusqu'au premier refus. Même mesure pour une révocation complète.

Limites. Les arrêts sont simulés par une exception levée au point voulu : les écritures déjà
envoyées sont acquittées, aucune n'est « à moitié écrite » côté serveur. La réconciliation est
lancée aussitôt ; en production elle n'agirait que sur les marqueurs assez anciens. Les appels
sont envoyés un par un.
"""

from __future__ import annotations

import statistics
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from .. import affichage as A
from .. import argent
from ..cassandra_db import journal
from ..connexions import Contexte
from ..domaine import Demande, maintenant, mois_de
from ..empreintes import empreinte_cle
from ..redis_db import controle
from ..services import ArretSimule, administration, consultation, synchronisation
from ..services.passerelle import POINTS_D_ARRET, Passerelle
from ..simulation.fournisseurs import FournisseursSimules
from . import figures as F
from .banc import application_d_essai
from .mesures import ecrire_csv, ms

TITRE = "Cohérence entre les deux bases"
EQUIPE, APPLICATION = "banc-e5", "banc-e5-app"
DUREES_DE_VIE = (1, 2, 4, 8)


class FournisseursObserves(FournisseursSimules):
    """Fournisseurs simulés qui retiennent ce qu'ils factureraient : la passerelle interrompue, elle, ne le sait plus."""

    def __init__(self, ctx: Contexte):
        super().__init__(ctx)
        self.factures: list[Decimal] = []

    def appeler(self, m, prompt, sortie_max, temperature, tokens_contexte=0, **options):
        resultat = super().appeler(m, prompt, sortie_max, temperature, tokens_contexte, **options)
        self.factures.append(m.cout(resultat.tokens_entree, resultat.tokens_sortie))
        return resultat


# --- a) arrêts au milieu d'un appel ---------------------------------------------------------------

def _etat(ctx: Contexte, mois: str, identifiants: list) -> dict:
    lignes = [journal.lire_appel(ctx.db, i) for i in identifiants]
    return {
        "marqueurs": len(controle.appels_en_cours(ctx.r, ctx.cles)),
        "engage": controle.lire_budget(ctx.r, ctx.cles, EQUIPE, mois).get("engage", 0),
        "depense": consultation.depense_du_mois(ctx, EQUIPE, mois, maintenant().date()),
        "statuts": Counter("aucune ligne" if l is None else l.statut for l in lignes),
    }


def _statuts(compte: Counter) -> str:
    return ", ".join(f"{n} {statut}" for statut, n in sorted(compte.items()))


def interruptions(ctx: Contexte, par_point: int = 30) -> list[dict]:
    cle = application_d_essai(ctx, APPLICATION, EQUIPE, cache="non")
    fournisseurs = FournisseursObserves(ctx)
    passerelle = Passerelle(ctx, fournisseurs)
    mois = mois_de(maintenant())
    passerelle.traiter(Demande(cle, "Appel d'amorçage : installe le budget de l'équipe dans Redis", modele="aquilon-moyen",
                               temperature=0.7, sortie_max=200))
    lignes = []
    for point, description in POINTS_D_ARRET.items():
        depart = _etat(ctx, mois, [])
        fournisseurs.factures.clear()
        identifiants = []
        for i in range(par_point):
            try:
                passerelle.traiter(Demande(cle, f"Question n° {i} interrompue au point « {point} »", modele="aquilon-moyen",
                                           temperature=0.7, sortie_max=200, tokens_contexte=600), arret=point)
            except ArretSimule as arret:
                identifiants.append(arret.reponse.appel_id)
        du = argent.en_micros(sum(fournisseurs.factures, Decimal(0)))
        arrete = _etat(ctx, mois, identifiants)
        debut = time.perf_counter()
        actions = synchronisation.reprendre_les_appels_interrompus(ctx)
        duree = (time.perf_counter() - debut) * 1000
        repare = _etat(ctx, mois, identifiants)
        issues = Counter("réservation libérée" if "libérée" in a else "consignation terminée" if "terminée" in a
                         else "consigné « interrompu »" if "interrompu" in a else "budget soldé" for a in actions)
        lignes.append({
            "point_d_arret": point, "description": description, "appels": len(identifiants),
            "arret_marqueurs": arrete["marqueurs"],
            "arret_engage_redis_micros": arrete["engage"] - depart["engage"],
            "arret_depense_cassandra_micros": arrete["depense"] - depart["depense"],
            "arret_ecart_micros": (arrete["engage"] - depart["engage"]) - (arrete["depense"] - depart["depense"]),
            "arret_lignes_appels_par_id": _statuts(arrete["statuts"]),
            "reprise_marqueurs": repare["marqueurs"],
            "reprise_engage_redis_micros": repare["engage"] - depart["engage"],
            "reprise_depense_cassandra_micros": repare["depense"] - depart["depense"],
            "reprise_ecart_micros": (repare["engage"] - depart["engage"]) - (repare["depense"] - depart["depense"]),
            "reprise_lignes_appels_par_id": _statuts(repare["statuts"]),
            "issue": _statuts(issues),
            "du_aux_fournisseurs_micros": du,
            "retenu_apres_reprise_micros": repare["depense"] - depart["depense"],
            "compte_en_trop_micros": (repare["depense"] - depart["depense"]) - du,
            "reprise_ms_par_appel": round(duree / max(1, len(actions)), 2),
        })
    return lignes


# --- b) clé révoquée et durée de vie du profil ------------------------------------------------------

def _une_cle(ctx: Contexte, duree_de_vie: int, numero: int) -> dict:
    essai = Contexte(ctx.config.avec(ttl_profil=duree_de_vie), ctx.db, ctx.r, ctx.cles)
    passerelle = Passerelle(essai)

    def demande(cle: str, texte: str) -> Demande:
        return Demande(cle, texte, modele="aquilon-moyen", temperature=0.7, sortie_max=40)

    # Régime établi : combien de lectures du profil vont jusqu'à Cassandra ?
    cle = administration.delivrer_cle(essai, APPLICATION, f"vie-{duree_de_vie}-{numero}")
    empreinte = empreinte_cle(cle)
    lectures, depuis_cassandra, debut = 0, 0, time.perf_counter()
    while time.perf_counter() - debut < 16:
        lectures += 1
        depuis_cassandra += consultation.profil_de_la_cle(essai, empreinte)[1] == "cassandra"
        time.sleep(0.05)

    # Révocation qui n'atteint pas Redis, juste après une mise en cache : le pire cas
    controle.oublier_profil(essai.r, essai.cles, empreinte)
    consultation.profil_de_la_cle(essai, empreinte)
    try:
        administration.revoquer_cle(essai, cle, arret_entre_les_bases=True)
    except ArretSimule:
        pass
    revoquee, acceptes = time.perf_counter(), 0
    while passerelle.traiter(demande(cle, f"Appel n° {acceptes} après révocation")).accepte:
        acceptes += 1
        time.sleep(0.05)
    fenetre = time.perf_counter() - revoquee

    # Révocation complète : Cassandra, puis effacement du profil en cache
    autre = administration.delivrer_cle(essai, APPLICATION, f"vie-{duree_de_vie}-{numero}-bis")
    passerelle.traiter(demande(autre, "Appel avant révocation"))
    administration.revoquer_cle(essai, autre)
    encore_acceptee = passerelle.traiter(demande(autre, "Appel après révocation")).accepte
    return {"duree_de_vie_s": duree_de_vie, "cle": numero, "lectures_du_profil": lectures,
            "lectures_dans_cassandra": depuis_cassandra, "fenetre_s": round(fenetre, 2),
            "appels_acceptes_apres_revocation": acceptes,
            "revocation_complete_appel_suivant_accepte": "oui" if encore_acceptee else "non"}


def revocations(ctx: Contexte, cles_par_duree: int = 5) -> list[dict]:
    application_d_essai(ctx, APPLICATION, EQUIPE, cache="non")
    with ThreadPoolExecutor(max_workers=len(DUREES_DE_VIE) * cles_par_duree) as groupe:
        futurs = [groupe.submit(_une_cle, ctx, duree, i) for duree in DUREES_DE_VIE for i in range(cles_par_duree)]
        return [f.result() for f in futurs]


def euros(micros: int) -> str:
    return f"{micros / 1_000_000:.6f} €".replace(".", ",")


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 5. {TITRE}")
    A.sous_titre("a) 30 appels interrompus à chacun des cinq points d'arrêt")
    lignes = interruptions(ctx)
    for numero, l in enumerate(lignes, start=1):
        A.note(f"{numero}. {l['point_d_arret']} — {l['description']}")
        A.tableau([
            ["réservations en suspens (marqueurs Redis)", l["arret_marqueurs"], l["reprise_marqueurs"]],
            ["budget engagé dans Redis", euros(l["arret_engage_redis_micros"]), euros(l["reprise_engage_redis_micros"])],
            ["dépense consignée dans Cassandra", euros(l["arret_depense_cassandra_micros"]), euros(l["reprise_depense_cassandra_micros"])],
            ["écart Redis − Cassandra", euros(l["arret_ecart_micros"]), euros(l["reprise_ecart_micros"])],
            ["lignes de appels_par_id", l["arret_lignes_appels_par_id"], l["reprise_lignes_appels_par_id"]],
        ], ["", "après l'arrêt", "après la réconciliation"])
    A.sous_titre("   Ce que la réconciliation a décidé, et ce que cela coûte")
    A.tableau([[l["point_d_arret"], l["issue"], euros(l["du_aux_fournisseurs_micros"]), euros(l["retenu_apres_reprise_micros"]),
                euros(l["compte_en_trop_micros"]), ms(l["reprise_ms_par_appel"])] for l in lignes],
              ["point d'arrêt", "issue des 30 appels", "dû", "retenu", "en trop", "par appel"],
              largeurs_max={"issue des 30 appels": 26})
    A.note("dû : ce que les fournisseurs factureront réellement pour ces 30 appels · retenu : dépense consignée au "
           "journal après la réconciliation · en trop : retenu − dû · par appel : durée de la réconciliation.")
    A.note("L'écart qui subsiste après l'arrêt est toujours égal au montant des réservations en suspens : les marqueurs "
           "le rendent visible et réparable. Quand l'issue est inconnue, la réconciliation retient le coût maximal "
           "réservé : la dépense n'est jamais sous-estimée, elle peut être surestimée.")

    A.sous_titre("b) Clé révoquée : durée de vie du profil en cache, fenêtre d'acceptation, lectures Cassandra")
    essais = revocations(ctx)
    synthese = []
    for duree in DUREES_DE_VIE:
        choisis = [e for e in essais if e["duree_de_vie_s"] == duree]
        fenetres = [e["fenetre_s"] for e in choisis]
        synthese.append({
            "duree_de_vie_s": duree, "cles": len(choisis),
            "lectures_cassandra_en_16_s_mediane": statistics.median(e["lectures_dans_cassandra"] for e in choisis),
            "lectures_du_profil_en_16_s_mediane": statistics.median(e["lectures_du_profil"] for e in choisis),
            "fenetre_min_s": min(fenetres), "fenetre_mediane_s": statistics.median(fenetres), "fenetre_max_s": max(fenetres),
            "appels_acceptes_apres_revocation_mediane": statistics.median(e["appels_acceptes_apres_revocation"] for e in choisis),
            "revocation_complete_appels_acceptes": sum(e["revocation_complete_appel_suivant_accepte"] == "oui" for e in choisis),
        })
    A.tableau([[f"{s['duree_de_vie_s']} s", s["cles"],
                f"{F.fr(s['lectures_cassandra_en_16_s_mediane'])} sur {F.fr(s['lectures_du_profil_en_16_s_mediane'])}",
                f"{F.fr(s['fenetre_min_s'], 2)} à {F.fr(s['fenetre_max_s'], 2)} s", F.fr(s["appels_acceptes_apres_revocation_mediane"]),
                f"{s['revocation_complete_appels_acceptes']} sur {s['cles']}"] for s in synthese],
              ["vie du profil", "clés", "lectures Cassandra", "fenêtre", "appels acceptés", "après effacement"])
    A.note("lectures Cassandra : lectures du profil allées jusqu'à Cassandra, sur le nombre de lectures faites en 16 s "
           "(une toutes les 50 ms) · fenêtre : temps pendant lequel la clé révoquée est encore acceptée quand le cache "
           "n'a pas été effacé · appels acceptés : appels servis pendant cette fenêtre, la clé étant utilisée en continu "
           "(médiane) · après effacement : clés encore acceptées à l'appel qui suit une révocation complète.")

    fig, ax = F.figure("Clé révoquée dont le profil est resté en cache : durée d'acceptation",
                       "Durée mesurée (s), cinq clés par durée de vie (points superposés) ; révocation juste après la mise en cache",
                       largeur=7.4, marges=(0.08, 0.16, 0.86, 0.60))
    ax.plot([0, 8.6], [0, 8.6], color=F.CONTEXTE, linewidth=1.0, zorder=2)
    ax.annotate("fenêtre = durée de vie", (6.6, 6.6), xytext=(-8, 6), textcoords="offset points", ha="right", va="bottom",
                fontsize=8, color=F.ENCRE_2)
    ax.plot([e["duree_de_vie_s"] for e in essais], [e["fenetre_s"] for e in essais], linestyle="none", marker="o",
            markersize=F.MARQUEUR, markerfacecolor=F.SERIES[0], markeredgecolor=F.SURFACE, markeredgewidth=F.ANNEAU, zorder=4)
    ax.set_xlim(0, 8.6)
    ax.set_ylim(0, 9.2)
    ax.set_xticks(list(DUREES_DE_VIE))
    ax.set_xlabel("durée de vie du profil en cache (s)", fontsize=8.5)
    F.axes_francais(ax)
    figure_1 = F.enregistrer(fig, "e5_fenetre_de_revocation")

    fig, ax = F.figure("Lectures du profil qui vont jusqu'à Cassandra, selon la durée de vie du cache",
                       "Nombre de lectures Cassandra en 16 s pour une clé lue toutes les 50 ms (médiane de cinq clés)",
                       largeur=7.4, hauteur=3.0, marges=(0.08, 0.19, 0.86, 0.52))
    F.colonnes_groupees(ax, [f"{s['duree_de_vie_s']} s" for s in synthese],
                        {"lectures Cassandra": [s["lectures_cassandra_en_16_s_mediane"] for s in synthese]})
    ax.set_xlabel("durée de vie du profil en cache", fontsize=8.5)
    F.axes_francais(ax, x=False)
    figure_2 = F.enregistrer(fig, "e5_lectures_cassandra")

    return {"tables": {"e5_interruptions": ecrire_csv("e5_interruptions", lignes), "e5_revocations": ecrire_csv("e5_revocations", essais),
                       "e5_revocations_synthese": ecrire_csv("e5_revocations_synthese", synthese)},
            "figures": [figure_1, figure_2], "interruptions": lignes, "revocations": synthese}
