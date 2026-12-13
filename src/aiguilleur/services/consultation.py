"""Lectures qui combinent les deux bases : Redis d'abord, Cassandra en repli."""

from __future__ import annotations

from datetime import date, timedelta

from .. import argent
from ..cassandra_db import catalogue as catalogue_c
from ..cassandra_db import comptes, journal
from ..connexions import Contexte
from ..domaine import TACHES, Modele
from ..redis_db import catalogue as catalogue_r
from ..redis_db import controle


def profil_de_reference(ctx: Contexte, empreinte: str) -> tuple[dict, set[str]]:
    """Le profil tel que Cassandra le connaît : la clé, puis son application. Renvoie (profil, modèles autorisés)."""
    cle = comptes.lire_cle(ctx.db, empreinte)
    application = comptes.lire_application(ctx.db, cle.app_id) if cle else None
    if cle is None or application is None:
        return {"statut": "inconnue"}, set()
    preferences = dict(application.preferences or {})
    profil = {
        "app_id": application.app_id,
        "equipe_id": application.equipe_id,
        "statut": cle.statut if application.statut == "active" else "revoquee",
        "quota_par_minute": str(application.quota_par_minute),
        "type": application.type,
        "cache": preferences.get("cache", "oui"),
    }
    return profil, set(application.modeles_autorises or ())


def mettre_en_cache_le_profil(ctx: Contexte, empreinte: str, profil: dict, modeles_autorises: set[str]) -> None:
    """Une clé inconnue est elle aussi retenue quelques secondes : des essais répétés avec une
    mauvaise clé ne provoquent pas une lecture Cassandra à chaque fois."""
    if profil["statut"] == "inconnue":
        controle.retenir_cle_inconnue(ctx.r, ctx.cles, empreinte)
    else:
        controle.ecrire_profil(ctx.r, ctx.cles, empreinte, profil, modeles_autorises, ctx.config.ttl_profil)


def profil_de_la_cle(ctx: Contexte, empreinte: str) -> tuple[dict, str]:
    """Profil associé à une clé d'API, selon le schéma Cache-Aside. Renvoie (profil, origine).

    1. lecture du cache Redis (HGETALL) ;
    2. en cas d'absence, lecture de la référence dans Cassandra (clé, puis application) ;
    3. écriture dans Redis avec une durée de vie, pour les appels suivants.
    """
    profil = controle.lire_profil(ctx.r, ctx.cles, empreinte)
    if profil:
        return profil, "redis"
    profil, modeles_autorises = profil_de_reference(ctx, empreinte)
    mettre_en_cache_le_profil(ctx, empreinte, profil, modeles_autorises)
    return profil, "cassandra"


def fiche_modele(ctx: Contexte, modele_id: str) -> tuple[Modele | None, str]:
    """Fiche d'un modèle : Redis d'abord ; si elle y manque, Cassandra, puis réinscription dans Redis."""
    m = catalogue_r.lire_modele(ctx.r, ctx.cles, modele_id)
    if m:
        return m, "redis"
    m = catalogue_c.lire_modele(ctx.db, modele_id)
    if m:
        catalogue_r.projeter(ctx.r, ctx.cles, m)
    return m, "cassandra"


def reconstruire_catalogue(ctx: Contexte) -> dict:
    """Reconstruit dans Redis toutes les fiches et tous les index à partir des tables Cassandra."""
    modeles = catalogue_c.tous_les_modeles(ctx.db)
    fournisseurs = {f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db)}
    supprimees = catalogue_r.remplacer_tout(ctx.r, ctx.cles, modeles, set(TACHES), fournisseurs)
    return {"modeles": len(modeles), "cles_supprimees": supprimees}


def jours_du_mois(mois: str, jusqu_a: date) -> list[date]:
    annee, numero = int(mois[:4]), int(mois[5:7])
    jour, jours = date(annee, numero, 1), []
    while jour.month == numero and jour <= jusqu_a:
        jours.append(jour)
        jour += timedelta(days=1)
    return jours


def depense_du_mois(ctx: Contexte, equipe_id: str, mois: str, jusqu_a: date, source: str = "journal") -> int:
    """Dépense d'une équipe sur un mois, en micro-euros, recalculée dans Cassandra.

    source='journal' : somme exacte, en lisant la partition de chaque application pour chaque jour ;
    source='usage'   : une seule partition de la table consolidée (exacte si la consolidation est à jour).
    """
    total = 0
    if source == "usage":
        for ligne in journal.usage_de_l_equipe(ctx.db, equipe_id, mois):
            total += argent.en_micros(ligne.cout)
        return total
    for application in comptes.applications_de_l_equipe(ctx.db, equipe_id):
        for jour in jours_du_mois(mois, jusqu_a):
            for ligne in journal.journee_de_l_application(ctx.db, application.app_id, jour):
                total += argent.en_micros(ligne.cout)
    return total


def reconstruire_budget(ctx: Contexte, equipe_id: str, mois: str, jusqu_a: date, source: str = "journal") -> dict:
    """Reconstitue dans Redis le budget d'une équipe à partir de Cassandra.

    Plafond : table `equipes`. Montant engagé : dépense consignée dans le journal, plus les
    réservations encore en cours (leurs marqueurs portent le montant réservé).
    """
    equipe = comptes.lire_equipe(ctx.db, equipe_id)
    if equipe is None:
        return {}
    depense = depense_du_mois(ctx, equipe_id, mois, jusqu_a, source)
    reserve = sum(int(marqueur.split("|")[3]) for marqueur, _ in controle.appels_en_cours(ctx.r, ctx.cles)
                  if marqueur.split("|")[1:3] == [equipe_id, mois])
    controle.initialiser_budget(ctx.r, ctx.cles, equipe_id, mois, argent.en_micros(equipe.budget_mensuel),
                                depense + reserve)
    return {"plafond": argent.en_micros(equipe.budget_mensuel), "depense": depense, "reserve": reserve}
