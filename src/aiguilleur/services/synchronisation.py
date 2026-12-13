"""Remettre Redis d'accord avec Cassandra : initialisation, détection des écarts, réparation.

Cassandra fait foi pour tout ce qui est durable (catalogue, comptes, journal). Tout ce que Redis
contient de durable en est dérivé et peut donc être reconstruit :

    fiches et index du catalogue   ← tables modeles, fournisseurs
    budget engagé du mois          ← journal du mois + réservations en cours
    classements des derniers jours ← usage consolidé
    profils des clés               ← rechargés à la demande (Cache-Aside)

Ce qui est éphémère par nature n'est pas reconstruit : compteurs de quota, sessions en cours,
réponses en cache, suspensions de fournisseurs, flux des derniers appels.
"""

from __future__ import annotations

import time
import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from .. import argent
from ..cassandra_db import catalogue as catalogue_c
from ..cassandra_db import comptes, en_date, journal
from ..connexions import Contexte
from ..domaine import EN_COURS, INTERROMPU, TACHES, Appel, maintenant, mois_de
from ..redis_db import catalogue as catalogue_r
from ..redis_db import classements, controle, verrous
from . import consultation
from .passerelle import appliquer_dans_redis

# --- catalogue -----------------------------------------------------------------------------------

def reconstruire_catalogue(ctx: Contexte) -> dict:
    return consultation.reconstruire_catalogue(ctx)


def verifier_catalogue(ctx: Contexte) -> list[str]:
    """Compare les fiches et les index Redis au catalogue Cassandra. Renvoie la liste des écarts."""
    r, cles = ctx.r, ctx.cles
    modeles = {m.modele_id: m for m in catalogue_c.tous_les_modeles(ctx.db)}
    dans_redis = set(r.zrange(cles.idx_prix(), 0, -1))
    ecarts = [f"modèle {i} : absent de Redis" for i in sorted(modeles.keys() - dans_redis)]
    ecarts += [f"modèle {i} : dans Redis mais plus dans Cassandra" for i in sorted(dans_redis - modeles.keys())]

    attendus: dict[str, set[str]] = defaultdict(set)
    taches, fournisseurs = set(TACHES), set()
    for identifiant, m in modeles.items():
        fiche, reference = catalogue_r.lire_fiche(r, cles, identifiant), m.en_fiche()
        if not fiche and identifiant in dans_redis:
            ecarts.append(f"fiche {identifiant} : absente de Redis alors que les index la citent")
        for champ in reference:
            if fiche and fiche.get(champ) != reference[champ]:
                ecarts.append(f"fiche {identifiant} : {champ} = « {fiche.get(champ)} » dans Redis, « {reference[champ]} » dans Cassandra")
        taches |= m.taches
        fournisseurs.add(m.fournisseur_id)
        attendus[cles.idx_fournisseur(m.fournisseur_id)].add(identifiant)
        attendus[cles.idx_statut(m.statut)].add(identifiant)
        for tache in m.taches:
            attendus[cles.idx_tache(tache)].add(identifiant)
            if m.statut == "actif":
                attendus[cles.idx_combine(tache)].add(identifiant)
    for cle in catalogue_r.cles_des_index(cles, taches, fournisseurs)[3:]:   # les trois index triés sont vus à part
        reel = set(r.zrange(cle, 0, -1)) if cle.endswith(":prix") else r.smembers(cle)
        nom = cle.removeprefix(cles.p + ":idx:modeles:")
        ecarts += [f"index {nom} : {i} manque" for i in sorted(attendus[cle] - reel)]
        ecarts += [f"index {nom} : {i} en trop" for i in sorted(reel - attendus[cle])]
    for identifiant, m in modeles.items():
        prix = r.zscore(cles.idx_prix(), identifiant)
        if prix is not None and abs(prix - float(m.prix_mixte)) > 1e-9:
            ecarts.append(f"index prix : {identifiant} classé à {prix}, prix de référence {m.prix_mixte}")
        for tache in sorted(m.taches) if m.statut == "actif" else ():
            prix = r.zscore(cles.idx_combine(tache), identifiant)
            if prix is not None and abs(prix - float(m.prix_mixte)) > 1e-9:
                ecarts.append(f"index actifs:{tache}:prix : {identifiant} classé à {prix}, prix de référence {m.prix_mixte}")
    return ecarts


# --- budgets -------------------------------------------------------------------------------------

def _reserves_en_cours(ctx: Contexte, equipe_id: str, mois: str) -> int:
    return sum(int(marqueur.split("|")[3]) for marqueur, _ in controle.appels_en_cours(ctx.r, ctx.cles)
               if marqueur.split("|")[1:3] == [equipe_id, mois])


def verifier_budgets(ctx: Contexte, jour: date | None = None) -> list[dict]:
    """Pour chaque équipe : le montant engagé dans Redis face à la dépense consignée dans Cassandra."""
    jour = jour or maintenant().date()
    mois, etats = mois_de(jour), []
    for equipe in comptes.lister_equipes(ctx.db):
        redis_ = controle.lire_budget(ctx.r, ctx.cles, equipe.equipe_id, mois)
        depense = consultation.depense_du_mois(ctx, equipe.equipe_id, mois, jour)
        reserve = _reserves_en_cours(ctx, equipe.equipe_id, mois)
        plafond = argent.en_micros(equipe.budget_mensuel)
        etats.append({
            "equipe_id": equipe.equipe_id, "mois": mois, "plafond": plafond, "depense_cassandra": depense,
            "reserve": reserve, "engage_redis": redis_.get("engage"), "plafond_redis": redis_.get("plafond"),
            "d_accord": bool(redis_) and redis_.get("engage") == depense + reserve and redis_.get("plafond") == plafond,
        })
    return etats


def reconstruire_budgets(ctx: Contexte, jour: date | None = None, source: str = "journal") -> int:
    jour = jour or maintenant().date()
    equipes = comptes.lister_equipes(ctx.db)
    for equipe in equipes:
        consultation.reconstruire_budget(ctx, equipe.equipe_id, mois_de(jour), jour, source)
    return len(equipes)


# --- classements ---------------------------------------------------------------------------------

def reconstruire_classements(ctx: Contexte, jours: list[date]) -> int:
    """Recalcule les classements quotidiens à partir de l'usage consolidé. Renvoie le nombre de jours écrits."""
    r, cles = ctx.r, ctx.cles
    par_jour: dict[str, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for equipe in comptes.lister_equipes(ctx.db):
        for mois in sorted({mois_de(j) for j in jours}):
            for ligne in journal.usage_de_l_equipe(ctx.db, equipe.equipe_id, mois):
                jour = en_date(ligne.jour)
                if jour not in jours or ligne.modele_id == "(aucun)":
                    continue
                servis = ligne.appels - ligne.appels_cache - ligne.erreurs
                d = par_jour[jour.isoformat()]
                d[classements.MODELES_APPELS][ligne.modele_id] += servis
                d[classements.MODELES_COUT][ligne.modele_id] += argent.en_micros(ligne.cout)
                d[classements.MODELES_LATENCE][ligne.modele_id] += ligne.duree_totale or 0
                d[classements.APPS_COUT][ligne.app_id] += argent.en_micros(ligne.cout)
    with r.pipeline() as t:
        for jour, par_nom in par_jour.items():
            for nom, scores in par_nom.items():
                cle = cles.classement(nom, jour)
                t.delete(cle)
                t.zadd(cle, {membre: score for membre, score in scores.items() if score})
                t.expire(cle, classements.DUREE_CLASSEMENT)
        t.execute()
    return len(par_jour)


# --- appels interrompus --------------------------------------------------------------------------

def appel_depuis_ligne(ligne) -> Appel:
    """Reconstitue un appel à partir de sa ligne dans `appels_par_id`."""
    return Appel(
        appel_id=ligne.appel_id, app_id=ligne.app_id, equipe_id=ligne.equipe_id, statut=ligne.statut,
        tache=ligne.tache or "dialogue", modele_demande=ligne.modele_demande, modele_servi=ligne.modele_servi,
        fournisseur_id=ligne.fournisseur_id, tokens_entree=ligne.tokens_entree or 0,
        tokens_sortie=ligne.tokens_sortie or 0, cout=ligne.cout or Decimal(0),
        cout_estime=ligne.cout_estime or Decimal(0), latence_ms=ligne.latence_ms or 0,
        empreinte_requete=ligne.empreinte_requete, parametres=dict(ligne.parametres or {}),
        essais=list(ligne.essais or ()), erreur=ligne.erreur, session_id=ligne.session_id, etape=ligne.etape,
    )


def reprendre_les_appels_interrompus(ctx: Contexte, age_minimal: float = 0.0) -> list[str]:
    """Traite les appels dont le budget a été réservé mais jamais soldé.

    Le marqueur Redis dit quelle réservation est en suspens ; Cassandra dit jusqu'où l'appel
    était allé. Trois cas :

      aucune ligne dans appels_par_id    l'appel n'a pas dépassé la réservation : on la libère ;
      ligne « en_cours »                 l'issue est inconnue. Si la consignation avait commencé, on
                                         la termine avec les données déjà écrites ; sinon l'appel est
                                         consigné « interrompu » au coût estimé (le fournisseur a
                                         peut-être été payé : pas de dépense sans trace) ;
      ligne à l'état final               le journal est complet : il ne manquait que le solde Redis.
    """
    actions = []
    for marqueur, _ in controle.appels_en_cours(ctx.r, ctx.cles, age_minimal):
        appel_id, equipe_id, mois, montant = controle.lire_marqueur(marqueur)
        ligne = journal.lire_appel(ctx.db, appel_id)
        if ligne is None:
            controle.liberer(ctx.r, ctx.cles, equipe_id, mois, montant, appel_id)
            actions.append(f"{appel_id} : aucune trace dans Cassandra → réservation de {argent.texte(montant)} libérée")
            continue
        appel = appel_depuis_ligne(ligne)
        if ligne.statut != EN_COURS:
            appliquer_dans_redis(ctx, appel, montant)
            actions.append(f"{appel_id} : déjà consigné « {ligne.statut} » → budget soldé au coût réel {argent.fr(appel.cout)} €")
            continue
        partielle = journal.lire_appel_de_l_application(ctx.db, appel.app_id, appel.jour, appel_id)
        if partielle is not None:
            appel.statut, appel.modele_servi = partielle.statut, partielle.modele_servi
            appel.tokens_entree, appel.tokens_sortie = partielle.tokens_entree, partielle.tokens_sortie
            appel.cout, appel.latence_ms = partielle.cout, partielle.latence_ms
            modele = catalogue_c.lire_modele(ctx.db, partielle.modele_servi) if partielle.modele_servi else None
            appel.fournisseur_id = modele.fournisseur_id if modele else None
            journal.clore_appel(ctx.db, appel, 0)
            appliquer_dans_redis(ctx, appel, montant)
            actions.append(f"{appel_id} : consignation inachevée → terminée (« {appel.statut} », {argent.fr(appel.cout)} €), budget soldé")
        else:
            appel.statut, appel.cout = INTERROMPU, appel.cout_estime
            appel.erreur = "passerelle arrêtée avant de connaître l'issue ; coût estimé retenu"
            journal.clore_appel(ctx.db, appel, 0)
            appliquer_dans_redis(ctx, appel, montant)
            actions.append(f"{appel_id} : issue inconnue → consigné « interrompu » au coût estimé {argent.fr(appel.cout)} €")
    return actions


# --- opérations d'ensemble -----------------------------------------------------------------------

def verifier(ctx: Contexte) -> dict:
    """État de l'accord entre les deux bases, sans rien modifier."""
    return {
        "catalogue": verifier_catalogue(ctx),
        "budgets": [b for b in verifier_budgets(ctx) if not b["d_accord"]],
        "appels_en_cours": [m for m, _ in controle.appels_en_cours(ctx.r, ctx.cles)],
    }


def reconcilier(ctx: Contexte, age_minimal: float = 0.0) -> dict:
    """Répare les écarts. Un verrou à durée limitée empêche deux réconciliations simultanées."""
    titulaire = uuid.uuid4().hex
    if not verrous.prendre(ctx.r, ctx.cles, "reconciliation", titulaire, 120):
        return {"verrou": "une réconciliation est déjà en cours"}
    try:
        rapport = {"appels": reprendre_les_appels_interrompus(ctx, age_minimal)}
        rapport["catalogue"] = verifier_catalogue(ctx)
        if rapport["catalogue"]:
            reconstruire_catalogue(ctx)
        rapport["budgets"] = []
        jour = maintenant().date()
        for etat in verifier_budgets(ctx, jour):
            if not etat["d_accord"]:
                consultation.reconstruire_budget(ctx, etat["equipe_id"], etat["mois"], jour)
                rapport["budgets"].append(etat)
        return rapport
    finally:
        verrous.rendre(ctx.r, ctx.cles, "reconciliation", titulaire)


def initialiser_redis(ctx: Contexte, jours_de_classement: int = 7, jour: date | None = None) -> dict:
    """Peuple un Redis vide à partir de Cassandra : catalogue, budgets du mois, classements récents."""
    debut = time.perf_counter()
    jour = jour or maintenant().date()
    bilan = {"catalogue": reconstruire_catalogue(ctx)["modeles"], "budgets": reconstruire_budgets(ctx, jour),
             "classements": reconstruire_classements(ctx, [jour - timedelta(days=i) for i in range(jours_de_classement)])}
    bilan["secondes"] = round(time.perf_counter() - debut, 2)
    return bilan
