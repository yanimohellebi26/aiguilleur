"""Étude D2 — Niveaux de cohérence, pannes de nœuds et recouvrement des quorums.

Questions
    Avec trois répliques, quelles opérations restent possibles quand un nœud, puis deux, sont arrêtés ?
    Une écriture acceptée peut-elle échapper à une lecture ultérieure, et quels niveaux l'empêchent ?
    Que devient un appel de la passerelle quand Cassandra ne peut plus atteindre le quorum ?

Protocole
    Grappe de trois nœuds A, B, C ; keyspace à trois répliques (chaque nœud détient toutes les données) ;
    schéma et petit jeu de données du projet. Les nœuds sont arrêtés proprement (ils préviennent leurs
    pairs), et l'on attend que les nœuds restants l'aient constaté avant de mesurer.
    a) Une écriture et une lecture du projet (quota d'une application, par clé primaire) aux niveaux ONE,
       QUORUM et ALL, avec trois, deux puis un nœud en service. Un refus est celui du coordinateur, qui
       indique le nombre de répliques exigées et le nombre de répliques en vie.
    b) Trois nœuds en service : durée de 200 écritures et de 200 lectures à chaque niveau.
    c) Une clé d'API est révoquée au niveau ONE pendant que C est arrêté. A et B sont ensuite arrêtés et C
       redémarre seul : on lui demande la clé au niveau ONE, puis au niveau QUORUM. Enfin A et B
       reviennent et la lecture au quorum est refaite.
    d) Vingt appels de la passerelle, tout le projet étant réglé au niveau QUORUM, avec trois, deux puis
       un nœud en service ; puis réconciliation une fois la grappe revenue.

Limites
    Trois nœuds sur une seule machine : les durées du point b) ne contiennent aucun délai de réseau,
    alors que c'est lui qui fait le coût d'un quorum entre machines ou entre datacenters. Les arrêts sont
    propres : un nœud qui tombe brutalement n'est déclaré absent qu'après quelques secondes, pendant
    lesquelles les requêtes qui l'attendent échouent sur un délai et non sur un refus immédiat. Un seul
    datacenter : LOCAL_QUORUM et EACH_QUORUM se confondent ici avec QUORUM. Cassandra dispose de mécanismes
    qui recopient après coup une écriture manquée par une réplique (hors programme) : la démonstration c)
    est construite pour que la lecture ait lieu avant qu'ils n'agissent.
"""

from __future__ import annotations

import statistics
import time
from datetime import timedelta

from cassandra import ConsistencyLevel

from .. import affichage as A
from .. import argent
from ..cassandra_db import comptes
from ..domaine import Demande, maintenant, mois_de
from ..empreintes import empreinte_cle
from ..experiences import figures as F
from ..experiences.banc import application_d_essai
from ..experiences.mesures import centile, ecrire_csv, ms
from ..redis_db import controle
from ..services import administration, consultation, synchronisation
from ..services.passerelle import Passerelle
from . import grappe as G

TITRE = "Niveaux de cohérence et pannes"
NIVEAUX = ("ONE", "QUORUM", "ALL")
EXIGEES = {"ONE": 1, "QUORUM": 2, "ALL": 3}             # avec trois répliques : quorum = ⌊3 / 2⌋ + 1 = 2
APPLICATION, EQUIPE = "banc-app", "banc"


def tenter(operation) -> str:
    """Exécute une opération ; renvoie « acceptée » ou le refus du coordinateur."""
    try:
        operation()
        return "acceptée"
    except Exception as erreur:
        refus = G.refus_du_coordinateur(erreur)
        if refus is None:                                         # délai dépassé, aucun nœud joignable…
            return f"échec ({type(erreur).__name__})"
        return f"refusée ({refus.required_replicas} exigées, {refus.alive_replicas} en vie)"


def ligne_de_matrice(db, en_service: str) -> list[dict]:
    lignes = []
    for operation, action in (
            ("écriture", lambda niveau: db.executer(comptes.CHANGER_QUOTA, [1_000_000, APPLICATION],
                                                    coherence=ConsistencyLevel.name_to_value[niveau])),
            ("lecture", lambda niveau: db.executer(comptes.LIRE_APPLICATION, [APPLICATION],
                                                   coherence=ConsistencyLevel.name_to_value[niveau]).one())):
        resultats = {niveau: tenter(lambda: action(niveau)) for niveau in NIVEAUX}
        lignes.append({"en_service": en_service, "operation": operation, **resultats})
    return lignes


def durees_par_niveau(db, mesures: int = 200) -> list[dict]:
    lignes = []
    for niveau in NIVEAUX:
        cl = ConsistencyLevel.name_to_value[niveau]
        for operation, action in (
                ("écriture", lambda: db.executer(comptes.CHANGER_QUOTA, [1_000_000, APPLICATION], coherence=cl)),
                ("lecture", lambda: db.executer(comptes.LIRE_APPLICATION, [APPLICATION], coherence=cl).one())):
            for _ in range(20):
                action()
            durees = []
            for _ in range(mesures):
                debut = time.perf_counter()
                action()
                durees.append((time.perf_counter() - debut) * 1000)
            lignes.append({"niveau": niveau, "repliques_attendues": EXIGEES[niveau], "operation": operation,
                           "mesures": mesures, "mediane_ms": round(statistics.median(durees), 3),
                           "p95_ms": round(centile(durees, 95), 3)})
    return lignes


def lire_statut(noeud: str, empreinte: str, niveau: str) -> str:
    """Statut de la clé d'après ce nœud coordinateur, au niveau demandé."""
    db = G.ouvrir_sur(G.nom_de(noeud), G.KEYSPACE, coherence=niveau)
    try:
        resultat = []
        verdict = tenter(lambda: resultat.append(comptes.lire_cle(db, empreinte)))
        return f"statut « {resultat[0].statut} »" if resultat else verdict
    finally:
        db.fermer()


def appels(passerelle: Passerelle, cle: str, combien: int, etiquette: str) -> dict:
    """Envoie des appels à la passerelle et compte ce qu'ils deviennent."""
    bilan = {"servis": 0, "refuses_par_cassandra": 0, "autres": 0}
    for i in range(combien):
        try:
            reponse = passerelle.traiter(Demande(cle, f"Question n° {i}, grappe réduite à {etiquette}",
                                                 modele="aquilon-moyen", temperature=0.7, sortie_max=60))
            bilan["servis" if reponse.verdict == "servi" else "autres"] += 1
        except Exception as erreur:
            if G.refus_du_coordinateur(erreur) is None:
                raise
            bilan["refuses_par_cassandra"] += 1
    return bilan


def etat_des_bases(ctx) -> dict:
    mois = mois_de(maintenant())
    return {"marqueurs": len(controle.appels_en_cours(ctx.r, ctx.cles)),
            "engage": controle.lire_budget(ctx.r, ctx.cles, EQUIPE, mois).get("engage", 0)}


def executer() -> dict:
    A.titre(f"Étude D2. {TITRE}")
    G.demarrer(journal=A.note)
    G.charger_le_jeu(journal=A.note)
    G.vider_redis()

    # Le projet branché sur la grappe, tout au niveau QUORUM. Le profil reste en cache pendant toute la démonstration.
    ctx = G.contexte("QUORUM", ttl_profil=3600)
    synchronisation.initialiser_redis(ctx)
    cle = application_d_essai(ctx, APPLICATION, EQUIPE)
    passerelle = Passerelle(ctx)
    passerelle.traiter(Demande(cle, "Appel d'amorçage : met le profil et le budget dans Redis", modele="aquilon-moyen",
                               temperature=0.7, sortie_max=60))
    cle_a_revoquer = administration.delivrer_cle(ctx, APPLICATION, "à révoquer")
    empreinte = empreinte_cle(cle_a_revoquer)
    A.note(f"Projet branché sur la grappe : keyspace « {G.KEYSPACE} », trois répliques, niveau QUORUM par défaut.")

    matrice, etapes, passages = [], [], []

    # --- trois nœuds en service ----------------------------------------------------------------------
    matrice += ligne_de_matrice(ctx.db, "3 (A, B, C)")
    durees = durees_par_niveau(ctx.db)
    passages.append({"en_service": "3 (A, B, C)", **appels(passerelle, cle, 20, "A, B, C"), **etat_des_bases(ctx)})
    etapes.append(["A B C", "clé délivrée (statut « active »)", "QUORUM", "—", "acceptée"])

    # --- C arrêté : la clé est révoquée au niveau ONE ----------------------------------------------------
    attente_c = G.arreter("C", restent="AB")
    matrice += ligne_de_matrice(ctx.db, "2 (A, B)")
    passages.append({"en_service": "2 (A, B)", **appels(passerelle, cle, 20, "A, B"), **etat_des_bases(ctx)})
    db_a = G.ouvrir_sur("cassandra-1", G.KEYSPACE, coherence="ONE")
    verdict = tenter(lambda: comptes.revoquer_cle(db_a, empreinte, maintenant()))
    db_a.fermer()
    etapes.append(["A B", "révocation de la clé", "ONE", "A", verdict])
    etapes.append(["A B", "lecture de la clé", "ONE", "B", lire_statut("B", empreinte, "ONE")])

    # --- B arrêté à son tour : il ne reste que A -------------------------------------------------------
    G.arreter("B", restent="A")
    matrice += ligne_de_matrice(ctx.db, "1 (A)")
    passages.append({"en_service": "1 (A)", **appels(passerelle, cle, 20, "A"), **etat_des_bases(ctx)})

    # --- A arrêté, C redémarre seul : il n'a jamais reçu la révocation -----------------------------------
    G.arreter("A", restent="")
    G.redemarrer("C", en_service_ensuite="C")
    etapes.append(["C", "lecture de la clé", "ONE", "C", lire_statut("C", empreinte, "ONE")])
    etapes.append(["C", "lecture de la clé", "QUORUM", "C", lire_statut("C", empreinte, "QUORUM")])

    # --- A et B reviennent --------------------------------------------------------------------------------
    G.redemarrer("AB", en_service_ensuite="ABC")
    etapes.append(["A B C", "lecture de la clé", "QUORUM", "C", lire_statut("C", empreinte, "QUORUM")])
    etapes.append(["A B C", "lecture de la clé", "ONE", "C", lire_statut("C", empreinte, "ONE")])

    # --- la grappe est revenue : réconciliation des appels restés en suspens -----------------------------------
    ctx.fermer()
    ctx = G.contexte("QUORUM", ttl_profil=3600)
    avant = etat_des_bases(ctx)
    debut = time.perf_counter()
    actions = synchronisation.reprendre_les_appels_interrompus(ctx)
    duree_reprise = (time.perf_counter() - debut) * 1000
    apres = etat_des_bases(ctx)
    depense = consultation.depense_du_mois(ctx, EQUIPE, mois_de(maintenant()), maintenant().date())
    G.vider_redis()
    ctx.fermer()

    # --- affichage -------------------------------------------------------------------------------------------
    A.sous_titre("a) Ce qui reste possible selon le nombre de nœuds en service (trois répliques)")
    A.requete("Cassandra", "UPDATE applications SET quota_par_minute = ? WHERE app_id = ?   -- l'écriture")
    A.requete("Cassandra", "SELECT * FROM applications WHERE app_id = ?                    -- la lecture")
    A.tableau([[l["en_service"], l["operation"], l["ONE"], l["QUORUM"], l["ALL"]] for l in matrice],
              ["en service", "opération", "ONE", "QUORUM", "ALL"])
    A.note("Réponses exigées : ONE 1, QUORUM 2 (⌊3 / 2⌋ + 1), ALL 3. Le coordinateur refuse sans rien tenter quand "
           f"il sait qu'il ne les obtiendra pas. Arrêt propre de C constaté par A et B en {attente_c:.0f} s.")

    A.sous_titre("b) Durée d'une opération selon le niveau, les trois nœuds en service")
    A.tableau([[l["niveau"], l["repliques_attendues"], l["operation"], l["mesures"], ms(l["mediane_ms"]), ms(l["p95_ms"])]
               for l in durees], ["niveau", "réponses attendues", "opération", "mesures", "médiane", "95e centile"])

    A.sous_titre("c) Une révocation écrite au niveau ONE, puis relue")
    A.tableau(etapes, ["en service", "opération", "niveau", "coordinateur", "résultat"])
    regles = []
    for w, r in (("ONE", "ONE"), ("QUORUM", "ONE"), ("ONE", "QUORUM"), ("QUORUM", "QUORUM"), ("ALL", "ONE"), ("ONE", "ALL")):
        total = EXIGEES[w] + EXIGEES[r]
        regles.append([w, r, f"{EXIGEES[w]} + {EXIGEES[r]} = {total}", "oui" if total > 3 else "non",
                       3 - EXIGEES[w], 3 - EXIGEES[r]])
    A.note("La règle W + R > RF, avec RF = 3 :")
    A.tableau(regles, ["écriture", "lecture", "W + R", "recouvrement", "pannes tolérées (écr.)", "pannes tolérées (lect.)"])
    A.note("recouvrement : toute lecture interroge au moins une réplique qui a reçu l'écriture · pannes tolérées : "
           "nombre de nœuds qui peuvent manquer sans que l'opération soit refusée.")

    A.sous_titre("d) Vingt appels de la passerelle, tout le projet au niveau QUORUM")
    A.tableau([[p["en_service"], p["servis"], p["refuses_par_cassandra"], p["marqueurs"]] for p in passages],
              ["nœuds en service", "appels servis", "interrompus (quorum inaccessible)", "réservations en suspens"])
    A.note("Avec un seul nœud, l'appel s'arrête à sa première écriture Cassandra (l'intention), après la réservation "
           "dans Redis : c'est une interruption « après la réservation », déjà étudiée dans l'expérience 5.")
    A.tableau([["avant la reprise", avant["marqueurs"], argent.texte(avant["engage"]), argent.texte(depense)],
               ["après la reprise", apres["marqueurs"], argent.texte(apres["engage"]), argent.texte(depense)]],
              ["grappe revenue à trois nœuds", "réservations en suspens", "engagé (Redis)", "dépensé (Cassandra)"])
    A.note(f"Reprise : {len(actions)} réservations libérées en {duree_reprise:.0f} ms. Cassandra n'en avait aucune "
           "trace : ces appels n'ont rien coûté, et le montant engagé retombe sur la dépense consignée.")

    donnees_etapes = [dict(zip(["en_service", "operation", "niveau", "coordinateur", "resultat"], e)) for e in etapes]
    return {"tables": {"d2_matrice": ecrire_csv("d2_matrice", matrice), "d2_durees": ecrire_csv("d2_durees", durees),
                       "d2_revocation": ecrire_csv("d2_revocation", donnees_etapes),
                       "d2_passerelle": ecrire_csv("d2_passerelle", passages)},
            "figures": [], "matrice": matrice, "durees": durees, "etapes": donnees_etapes, "passages": passages,
            "reprise": {"avant": avant, "apres": apres, "actions": len(actions)}}
