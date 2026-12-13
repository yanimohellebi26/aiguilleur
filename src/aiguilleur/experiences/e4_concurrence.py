"""Expérience 4 — Concurrence et transactions : réserver un budget sans le dépasser, solder sans compter deux fois.

Questions.
  a) Plusieurs appels simultanés réservent une part du budget d'une même équipe. « Lire le montant
     engagé, vérifier le plafond, incrémenter » tient en trois temps : que se passe-t-il quand
     d'autres clients s'intercalent, et que coûte chacune des deux protections possibles ?
  b) Le solde d'un appel modifie plusieurs clés (budget, marqueur d'appel en cours, classements,
     compteurs, flux). Que reste-t-il si le client s'arrête au milieu, selon que les commandes
     partent une à une ou dans une transaction ?

Protocole.
  a) Le budget permet exactement 100 réservations. N clients simultanés (1 à 32) réservent en
     boucle jusqu'au premier refus, de quatre façons :
       sans protection            HMGET, vérification dans l'application, HINCRBY ;
       WATCH / MULTI / EXEC       la fonction du projet (`controle.reserver`) : la transaction est
                                  abandonnée et rejouée si le budget a changé depuis sa lecture ;
       verrou SET NX EX           prise d'un verrou, lecture, écriture, restitution du verrou ;
       incrémenter puis corriger  HINCRBY d'abord (atomique, il renvoie le nouveau montant) ; si
                                  le plafond est dépassé, HINCRBY du montant opposé et refus.
     30 répétitions par cas. On relève les réservations acceptées (100 attendues), les
     transactions rejouées ou les prises de verrou manquées, et le débit.
     Variante à montants mélangés : 16 clients, dont 8 réservent 7 unités à la fois et 8 une seule ;
     on relève la part du budget restée inutilisée quand tous les clients ont essuyé un refus.
  b) 200 appels sont réservés puis soldés, chaque solde étant interrompu après un nombre de
     commandes tiré au hasard. Dans un cas les commandes partent une à une ; dans l'autre elles
     sont mises en file après MULTI et la connexion est coupée avant EXEC. On applique ensuite la
     règle de reprise du projet : rejouer le solde de tout appel dont le marqueur est encore là.

Limites. Les clients sont des fils d'exécution d'un même processus Python : ils ne calculent pas
en parallèle, mais leurs commandes s'entrelacent bien sur le serveur, ce qui suffit à produire
les courses. Les débits mesurés sont ceux de ce client, pas ceux de Redis.
"""

from __future__ import annotations

import random
import statistics
import threading
import time
import uuid
from decimal import Decimal

from .. import affichage as A
from ..connexions import Contexte
from ..domaine import OK, Appel, mois_de, nouvel_identifiant
from ..redis_db import classements, controle, entretien, verrous
from ..redis_db.cles import Cles
from ..services.passerelle import heure_de, mettre_en_file_l_issue
from . import figures as F
from .mesures import ecrire_csv, milliers, ms, resume

TITRE = "Concurrence et transactions"
CLIENTS = (1, 2, 4, 8, 16, 32)
CAPACITE, MONTANT = 100, 1_000                 # 100 réservations de 1 000 micro-euros
EQUIPE, MOIS = "banc-e4", "2026-12"
FACONS = ("sans protection", "WATCH / MULTI / EXEC", "verrou SET NX EX", "incrémenter puis corriger")


# --- a) trois façons de réserver ---------------------------------------------------------------------

def sans_protection(r, cles: Cles, montant: int = MONTANT) -> tuple[bool, int]:
    cle = cles.budget(EQUIPE, MOIS)
    plafond, engage = r.hmget(cle, "plafond", "engage")
    if int(engage or 0) + montant > int(plafond):
        return False, 0
    r.hincrby(cle, "engage", montant)                 # un autre client a pu écrire entre-temps
    return True, 0


def avec_watch(r, cles: Cles, montant: int = MONTANT) -> tuple[bool, int]:
    reservation = controle.reserver(r, cles, EQUIPE, MOIS, montant, uuid.uuid4(), tentatives_max=100_000)
    return reservation.acceptee, reservation.tentatives - 1


def avec_verrou(r, cles: Cles, montant: int = MONTANT) -> tuple[bool, int]:
    titulaire, manquees = uuid.uuid4().hex, 0
    while not verrous.prendre(r, cles, f"budget:{EQUIPE}", titulaire, 5):
        manquees += 1
        time.sleep(0.0002)
    try:
        return sans_protection(r, cles, montant)[0], manquees   # la même suite de commandes, mais seul à l'exécuter
    finally:
        verrous.rendre(r, cles, f"budget:{EQUIPE}", titulaire)


def incrementer_puis_corriger(r, cles: Cles, montant: int = MONTANT) -> tuple[bool, int]:
    cle = cles.budget(EQUIPE, MOIS)
    engage = r.hincrby(cle, "engage", montant)        # la commande est atomique : chaque client reçoit un montant différent
    if engage > CAPACITE * MONTANT:
        r.hincrby(cle, "engage", -montant)            # trop : on rend ce que l'on vient de prendre
        return False, 0
    return True, 0


RESERVER = dict(zip(FACONS, (sans_protection, avec_watch, avec_verrou, incrementer_puis_corriger)))


def une_course(r, cles: Cles, facon: str, clients: int, montants: tuple[int, ...] = (1,)) -> dict:
    """N clients réservent jusqu'au premier refus. Renvoie ce qui a été accepté et ce que cela a coûté.

    `montants` : nombre d'unités réservées à chaque fois par le client i (pris à tour de rôle).
    """
    controle.initialiser_budget(r, cles, EQUIPE, MOIS, CAPACITE * MONTANT, engage=0)
    r.delete(cles.en_cours())
    depart = threading.Barrier(clients + 1)
    acceptees, reprises = [0] * clients, [0] * clients

    def client(i: int) -> None:
        depart.wait()
        montant = montants[i % len(montants)] * MONTANT
        while True:
            acceptee, en_plus = RESERVER[facon](r, cles, montant)
            reprises[i] += en_plus
            if not acceptee:
                return
            acceptees[i] += 1

    fils = [threading.Thread(target=client, args=(i,)) for i in range(clients)]
    for f in fils:
        f.start()
    depart.wait()
    debut = time.perf_counter()
    for f in fils:
        f.join()
    duree = time.perf_counter() - debut
    engage = controle.lire_budget(r, cles, EQUIPE, MOIS)["engage"]
    return {"acceptees": sum(acceptees), "engage_final": engage, "en_trop": engage // MONTANT - CAPACITE,
            "inutilise": CAPACITE - engage // MONTANT,
            "reprises": sum(reprises), "duree_ms": duree * 1000, "debit_par_s": sum(acceptees) / duree}


def reservations(ctx: Contexte, repetitions: int = 30) -> list[dict]:
    r, cles = ctx.r, Cles(f"{ctx.cles.p}:e4")
    lignes = []
    for facon in FACONS:
        for clients in CLIENTS:
            courses = [une_course(r, cles, facon, clients) for _ in range(repetitions)]
            en_trop = [c["en_trop"] for c in courses]
            lignes.append({
                "facon": facon, "clients": clients, "repetitions": repetitions,
                "acceptees_mediane": statistics.median(c["acceptees"] for c in courses),
                "en_trop_mediane": statistics.median(en_trop), "en_trop_max": max(en_trop),
                "courses_avec_depassement": sum(1 for x in en_trop if x > 0),
                "reprises_par_reservation": round(statistics.median(c["reprises"] / c["acceptees"] for c in courses), 2),
                "debit_median_par_s": round(statistics.median(c["debit_par_s"] for c in courses)),
                "duree_mediane_ms": round(statistics.median(c["duree_ms"] for c in courses), 1),
            })
    entretien.vider(r, cles)
    return lignes


def montants_melanges(ctx: Contexte, repetitions: int = 30, clients: int = 16) -> list[dict]:
    """Huit clients réservent 7 unités à la fois, huit une seule : que reste-t-il d'inutilisé à la fin ?"""
    r, cles = ctx.r, Cles(f"{ctx.cles.p}:e4")
    lignes = []
    for facon in ("WATCH / MULTI / EXEC", "incrémenter puis corriger"):
        courses = [une_course(r, cles, facon, clients, montants=(7, 1)) for _ in range(repetitions)]
        inutilise = [c["inutilise"] for c in courses]
        lignes.append({"facon": facon, "clients": clients, "repetitions": repetitions,
                       "en_trop_max": max(c["en_trop"] for c in courses),
                       "inutilise_mediane": statistics.median(inutilise), "inutilise_max": max(inutilise),
                       "courses_avec_budget_inutilise": sum(1 for x in inutilise if x > 0)})
    entretien.vider(r, cles)
    return lignes


# --- b) solde interrompu ---------------------------------------------------------------------------

def commandes_du_solde(ctx: Contexte, appel: Appel, montant_reserve: int) -> list[tuple]:
    """Les commandes Redis du solde d'un appel, telles que la passerelle les met en file."""
    with ctx.r.pipeline() as t:
        mettre_en_file_l_issue(t, ctx, appel, montant_reserve)
        commandes = [arguments for arguments, _ in t.command_stack]
        t.reset()
    return commandes


def interrompre_une_a_une(r, commandes: list[tuple], apres: int) -> None:
    for commande in commandes[:apres]:
        r.execute_command(*commande)                 # chaque commande est exécutée dès son envoi


def interrompre_avant_exec(r, commandes: list[tuple], apres: int) -> None:
    """MULTI, quelques commandes mises en file, puis la connexion est coupée : EXEC n'arrive jamais."""
    connexion = r.connection_pool.get_connection()
    try:
        connexion.send_command("MULTI")
        connexion.read_response()
        for commande in commandes[:apres]:
            connexion.send_command(*commande)
            connexion.read_response()                # QUEUED
    finally:
        connexion.disconnect()
        r.connection_pool.release(connexion)


def soldes_interrompus(ctx: Contexte, appels: int = 200) -> tuple[list[dict], list[dict]]:
    r = ctx.r
    reel, reserve = 600, MONTANT
    bilans, durees = [], []
    for mode, interrompre in (("commandes envoyées une à une", interrompre_une_a_une),
                              ("MULTI … EXEC (connexion coupée avant EXEC)", interrompre_avant_exec)):
        essai = Contexte(ctx.config, ctx.db, r, Cles(f"{ctx.cles.p}:e4:{'file' if 'MULTI' in mode else 'une'}"))
        cles, tirage = essai.cles, random.Random(4)
        controle.initialiser_budget(r, cles, EQUIPE, MOIS, 10**9, engage=0)
        etats = {"rien": 0, "partiel": 0}
        marqueur_present_budget_corrige = marqueur_absent_reste_non_applique = 0
        jour = heure = None
        for _ in range(appels):
            appel = Appel(nouvel_identifiant(), "banc-app", EQUIPE, OK, modele_servi="aquilon-moyen", fournisseur_id="aquilon",
                          tokens_entree=900, tokens_sortie=200, cout=Decimal(reel) / 1_000_000, latence_ms=800)
            jour, heure = appel.jour.isoformat(), heure_de(appel.instant)
            controle.reserver(r, cles, EQUIPE, mois_de(appel.instant), reserve, appel.appel_id)
            commandes = commandes_du_solde(essai, appel, reserve)
            avant = (r.hgetall(cles.budget(EQUIPE, MOIS)), r.zcard(cles.en_cours()), r.hgetall(cles.stats_jour(jour)),
                     r.llen(cles.recents()))
            apres_k = tirage.randint(1, len(commandes) - 1)
            interrompre(r, commandes, apres_k)
            apres = (r.hgetall(cles.budget(EQUIPE, MOIS)), r.zcard(cles.en_cours()), r.hgetall(cles.stats_jour(jour)),
                     r.llen(cles.recents()))
            etats["rien" if apres == avant else "partiel"] += 1
            marqueur = controle.marqueur(appel.appel_id, EQUIPE, MOIS, reserve)
            encore_la = r.zscore(cles.en_cours(), marqueur) is not None
            if apres != avant and encore_la:
                marqueur_present_budget_corrige += 1
            if apres != avant and not encore_la:
                marqueur_absent_reste_non_applique += 1
            if encore_la:                                # règle de reprise : marqueur présent → on rejoue le solde
                with r.pipeline() as t:
                    mettre_en_file_l_issue(t, essai, appel, reserve)
                    t.execute()
        budget = controle.lire_budget(r, cles, EQUIPE, MOIS)
        stats = classements.stats_jour(r, cles, jour)
        bilans.append({
            "mode": mode, "soldes_interrompus": appels, "commandes_par_solde": len(commandes),
            "etat_apres_arret_rien_applique": etats["rien"], "etat_apres_arret_partiel": etats["partiel"],
            "marqueur_present_mais_budget_deja_corrige": marqueur_present_budget_corrige,
            "marqueur_retire_mais_suite_non_appliquee": marqueur_absent_reste_non_applique,
            "engage_attendu_micros": appels * reel, "engage_apres_reprise_micros": budget["engage"],
            "appels_attendus": appels, "appels_comptes_au_budget": budget.get("appels", 0),
            "appels_comptes_dans_les_statistiques": stats.get("appels", 0),
            "marqueurs_restants": r.zcard(cles.en_cours()),
        })

        # Durée d'un solde complet, dans chacun des deux modes
        def solde_complet(en_transaction: bool) -> float:
            appel = Appel(nouvel_identifiant(), "banc-app", EQUIPE, OK, modele_servi="aquilon-moyen", fournisseur_id="aquilon",
                          tokens_entree=900, tokens_sortie=200, cout=Decimal(reel) / 1_000_000, latence_ms=800)
            controle.reserver(r, cles, EQUIPE, MOIS, reserve, appel.appel_id)
            commandes = commandes_du_solde(essai, appel, reserve)
            debut = time.perf_counter()
            if en_transaction:
                with r.pipeline() as t:
                    mettre_en_file_l_issue(t, essai, appel, reserve)
                    t.execute()
            else:
                for commande in commandes:
                    r.execute_command(*commande)
            return (time.perf_counter() - debut) * 1000

        en_transaction = "MULTI" in mode
        mesures = [solde_complet(en_transaction) for _ in range(210)][10:]
        durees.append({"mode": "une transaction MULTI … EXEC" if en_transaction else "commandes envoyées une à une",
                       "commandes": len(commandes), "allers_retours": 1 if en_transaction else len(commandes),
                       **resume(mesures)})
        entretien.vider(r, cles)
    return bilans, durees


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 4. {TITRE}")
    A.sous_titre(f"a) {CAPACITE} réservations possibles, N clients simultanés, 30 courses par cas")
    lignes = reservations(ctx)
    A.tableau([[l["facon"], l["clients"], F.fr(l["acceptees_mediane"]), l["en_trop_max"],
                f"{l['courses_avec_depassement']} sur {l['repetitions']}", A.cellule(l["reprises_par_reservation"]),
                milliers(l["debit_median_par_s"])] for l in lignes],
              ["façon de réserver", "clients", "acceptées", "en trop (max)", "dépassements", "reprises", "par seconde"])
    A.note("acceptées : médiane des 30 courses (100 attendues) · en trop : plus grand dépassement observé · "
           "dépassements : courses où le plafond a été franchi · reprises : par réservation acceptée, transactions "
           "abandonnées puis rejouées (WATCH) ou prises de verrou manquées (SET NX) · par seconde : réservations "
           "acceptées par seconde (médiane).")

    A.note("Montants mélangés (16 clients : 8 réservent 7 unités à la fois, 8 une seule), 30 courses :")
    melanges = montants_melanges(ctx)
    A.tableau([[m["facon"], m["en_trop_max"], F.fr(m["inutilise_mediane"]), m["inutilise_max"],
                f"{m['courses_avec_budget_inutilise']} sur {m['repetitions']}"] for m in melanges],
              ["façon de réserver", "en trop (max)", "inutilisé (médiane)", "inutilisé (max)", "courses"])
    A.note("inutilisé : unités du budget encore libres quand tous les clients ont essuyé un refus (sur 100) · "
           "courses : celles où il restait du budget inutilisé.")

    A.sous_titre("b) 200 soldes interrompus au milieu, puis reprise des appels dont le marqueur est encore là")
    bilans, durees = soldes_interrompus(ctx)
    lignes_b = [
        ("commandes d'un solde", "commandes_par_solde"),
        ("après l'arrêt : rien n'est appliqué", "etat_apres_arret_rien_applique"),
        ("après l'arrêt : solde appliqué en partie", "etat_apres_arret_partiel"),
        ("  dont marqueur présent, budget déjà corrigé", "marqueur_present_mais_budget_deja_corrige"),
        ("  dont marqueur retiré, suite jamais appliquée", "marqueur_retire_mais_suite_non_appliquee"),
        ("après la reprise : montant engagé (attendu 120 000)", "engage_apres_reprise_micros"),
        ("après la reprise : appels comptés au budget (attendu 200)", "appels_comptes_au_budget"),
        ("après la reprise : appels dans les statistiques (attendu 200)", "appels_comptes_dans_les_statistiques"),
        ("après la reprise : marqueurs restants (attendu 0)", "marqueurs_restants"),
    ]
    A.tableau([[nom] + [milliers(b[champ]) for b in bilans] for nom, champ in lignes_b],
              ["", "une à une", "MULTI … EXEC"], largeurs_max={"": 62})
    A.tableau([[d["mode"], d["commandes"], d["allers_retours"], d["n"], ms(d["mediane_ms"]), ms(d["p95_ms"])] for d in durees],
              ["solde complet", "commandes", "allers-retours", "mesures", "médiane", "95e centile"])

    fig, ax = F.figure(f"Réservations acceptées au-delà du plafond ({CAPACITE} réservations possibles)",
                       "Plus grand dépassement observé sur 30 courses, selon le nombre de clients simultanés",
                       marges=(0.08, 0.16, 0.72, 0.60))
    naive = [l for l in lignes if l["facon"] == "sans protection"]
    F.courbes(ax, [l["clients"] for l in naive], {"sans protection": [l["en_trop_max"] for l in naive]})
    ax.plot([l["clients"] for l in naive], [0] * len(naive), color=F.CONTEXTE, linewidth=F.TRAIT, zorder=2)
    ax.annotate("sans protection", (naive[-1]["clients"], naive[-1]["en_trop_max"]), xytext=(7, 0), textcoords="offset points",
                ha="left", va="center", fontsize=8.5, color=F.ENCRE, annotation_clip=False)
    ax.annotate("les trois autres façons : aucun dépassement", (naive[-1]["clients"], 0), xytext=(0, 5),
                textcoords="offset points", ha="right", va="bottom", fontsize=8.5, color=F.ENCRE)
    ax.set_xticks(list(CLIENTS))
    ax.set_ylim(-0.6, max(l["en_trop_max"] for l in naive) * 1.15 + 1)
    ax.set_xlabel("clients simultanés", fontsize=8.5)
    F.axes_francais(ax)
    figure_1 = F.enregistrer(fig, "e4_depassement")

    fig, ax = F.figure("Débit des réservations selon le nombre de clients simultanés",
                       "Réservations acceptées par seconde (médiane de 30 courses), abscisse logarithmique",
                       hauteur=3.8, marges=(0.10, 0.15, 0.85, 0.53), log_x=True)
    F.courbes(ax, list(CLIENTS), {f: [l["debit_median_par_s"] for l in lignes if l["facon"] == f] for f in FACONS},
              etiquettes_de_fin=False, colonnes_de_legende=2)
    ax.set_xticks(list(CLIENTS))
    ax.set_ylim(0, None)
    ax.set_xlabel("clients simultanés", fontsize=8.5)
    F.axes_francais(ax)
    figure_2 = F.enregistrer(fig, "e4_debit")

    return {"tables": {"e4_reservations": ecrire_csv("e4_reservations", lignes),
                       "e4_montants_melanges": ecrire_csv("e4_montants_melanges", melanges),
                       "e4_soldes_interrompus": ecrire_csv("e4_soldes_interrompus", bilans),
                       "e4_duree_du_solde": ecrire_csv("e4_duree_du_solde", durees)},
            "figures": [figure_1, figure_2], "reservations": lignes, "melanges": melanges, "soldes": bilans, "durees": durees}
