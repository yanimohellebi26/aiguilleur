"""Modifications qui touchent les deux bases.

Règle d'écriture : Cassandra d'abord (c'est la référence), Redis ensuite (fiche, index ou cache
à remettre d'accord). Si l'exécution s'arrête entre les deux, la référence est juste et Redis est
en retard : l'écart se détecte et se répare (voir `synchronisation`). L'ordre inverse laisserait
Redis annoncer une modification que la référence n'a jamais reçue.

Chaque fonction accepte `arret_entre_les_bases=True` pour provoquer cet arrêt et l'étudier.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

from .. import argent
from ..cassandra_db import catalogue as catalogue_c
from ..cassandra_db import comptes, journal
from ..connexions import Contexte
from ..domaine import Modele, Tarif, maintenant, mois_de
from ..empreintes import empreinte_cle
from ..redis_db import cache, classements, controle, sessions
from ..redis_db import catalogue as catalogue_r
from . import ArretSimule, consultation


def _arret(demande: bool, description: str) -> None:
    if demande:
        raise ArretSimule(f"arrêt simulé : {description}")


def _modele(ctx: Contexte, modele_id: str) -> Modele:
    m = catalogue_c.lire_modele(ctx.db, modele_id)
    if m is None:
        raise KeyError(f"modèle inconnu : {modele_id}")
    return m


# --- catalogue (F3, F14) -----------------------------------------------------------------------

def ajouter_modele(ctx: Contexte, m: Modele, arret_entre_les_bases: bool = False) -> None:
    catalogue_c.enregistrer_modele(ctx.db, m)                       # 1. Cassandra : deux tables
    _arret(arret_entre_les_bases, "modèle écrit dans Cassandra, pas encore dans Redis")
    catalogue_r.projeter(ctx.r, ctx.cles, m)                        # 2. Redis : fiche et index


def changer_tarif(ctx: Contexte, modele_id: str, prix_entree: Decimal, prix_sortie: Decimal,
                  effet: datetime | None = None, arret_entre_les_bases: bool = False) -> Modele:
    """Change le tarif d'un modèle. Le coût des appels déjà consignés ne change pas : il a été
    calculé et écrit au moment de chaque appel."""
    m = _modele(ctx, modele_id)
    tarif = Tarif(Decimal(str(prix_entree)), Decimal(str(prix_sortie)), m.tarif.devise)
    catalogue_c.changer_tarif(ctx.db, m, tarif, effet)             # 1. Cassandra : deux tables
    _arret(arret_entre_les_bases, "tarif changé dans Cassandra, pas encore dans Redis")
    m = _modele(ctx, modele_id)                                     # relu : c'est la référence qui décide
    catalogue_r.projeter(ctx.r, ctx.cles, m)                        # 2. Redis : fiche, index de prix, index combinés
    return m


def changer_statut(ctx: Contexte, modele_id: str, statut: str, arret_entre_les_bases: bool = False) -> Modele:
    """Active ou désactive un modèle."""
    m = _modele(ctx, modele_id)
    catalogue_c.changer_statut(ctx.db, m, statut)
    _arret(arret_entre_les_bases, "statut changé dans Cassandra, pas encore dans Redis")
    m.statut = statut
    catalogue_r.projeter(ctx.r, ctx.cles, m)
    return m


def changer_taches(ctx: Contexte, modele_id: str, ajouter: set[str] = frozenset(),
                   retirer: set[str] = frozenset()) -> Modele:
    m = _modele(ctx, modele_id)
    if ajouter:
        catalogue_c.ajouter_taches(ctx.db, m, set(ajouter))
    if retirer:
        catalogue_c.retirer_taches(ctx.db, m, set(retirer))
    m = _modele(ctx, modele_id)
    catalogue_r.projeter(ctx.r, ctx.cles, m)
    return m


def publier_version(ctx: Contexte, modele_id: str, version: str) -> int:
    """Nouvelle version d'un modèle : les réponses en cache de l'ancienne deviennent caduques.

    Renvoie la nouvelle génération du cache. L'invalidation est un simple INCR : les anciennes
    réponses ne sont plus jamais demandées et expirent d'elles-mêmes.
    """
    m = _modele(ctx, modele_id)
    catalogue_c.changer_version(ctx.db, modele_id, version)
    m.version = version
    catalogue_r.projeter(ctx.r, ctx.cles, m)
    return cache.invalider_modele(ctx.r, ctx.cles, modele_id)


# --- applications et clés (F4, F5) ---------------------------------------------------------------

def creer_application(ctx: Contexte, app_id: str, equipe_id: str, nom: str, type_: str, quota_par_minute: int,
                      modeles_autorises: set[str], preferences: dict[str, str] | None = None,
                      etiquettes: set[str] | None = None) -> None:
    """Rien à écrire dans Redis : le profil y sera chargé au premier appel (Cache-Aside)."""
    if comptes.lire_equipe(ctx.db, equipe_id) is None:
        raise KeyError(f"équipe inconnue : {equipe_id}")
    comptes.creer_application(ctx.db, app_id, equipe_id, nom, type_, quota_par_minute, set(modeles_autorises),
                              preferences or {}, etiquettes or set(), maintenant())


def delivrer_cle(ctx: Contexte, app_id: str, libelle: str = "clé", cle: str | None = None) -> str:
    """Délivre une clé d'API. Elle n'est montrée qu'ici : les bases n'en gardent que l'empreinte."""
    application = comptes.lire_application(ctx.db, app_id)
    if application is None:
        raise KeyError(f"application inconnue : {app_id}")
    cle = cle or f"oct_{app_id}_{secrets.token_hex(8)}"
    empreinte = empreinte_cle(cle)
    comptes.enregistrer_cle(ctx.db, empreinte, app_id, application.equipe_id, libelle, maintenant())
    controle.oublier_profil(ctx.r, ctx.cles, empreinte)             # au cas où elle aurait été retenue « inconnue »
    return cle


def revoquer_cle(ctx: Contexte, cle: str, arret_entre_les_bases: bool = False) -> str:
    """Révoque une clé. Renvoie son empreinte.

    1. Cassandra : la clé passe à « revoquee » ;
    2. Redis : le profil en cache est supprimé, le prochain appel relira la référence.
    Si l'étape 2 n'a pas lieu, la clé reste acceptée jusqu'à l'expiration du profil en cache :
    la durée de vie du cache borne l'écart.
    """
    empreinte = empreinte_cle(cle)
    comptes.revoquer_cle(ctx.db, empreinte, maintenant())
    _arret(arret_entre_les_bases, "clé révoquée dans Cassandra, profil encore en cache dans Redis")
    controle.oublier_profil(ctx.r, ctx.cles, empreinte)
    return empreinte


def supprimer_cle(ctx: Contexte, cle: str) -> None:
    """Supprime définitivement une clé : Cassandra (clé, puis profil de l'application), puis le cache Redis."""
    empreinte = empreinte_cle(cle)
    ligne = comptes.lire_cle(ctx.db, empreinte)
    comptes.supprimer_cle(ctx.db, empreinte, ligne.app_id if ligne else None)
    controle.oublier_profil(ctx.r, ctx.cles, empreinte)


def _oublier_les_profils(ctx: Contexte, app_id: str) -> int:
    """Invalide le profil en cache de toutes les clés d'une application."""
    application = comptes.lire_application(ctx.db, app_id)
    empreintes = list(application.cles or ()) if application else []
    for empreinte in empreintes:
        controle.oublier_profil(ctx.r, ctx.cles, empreinte)
    ctx.r.delete(ctx.cles.app_modeles(app_id))
    return len(empreintes)


def modifier_application(ctx: Contexte, app_id: str, quota_par_minute: int | None = None,
                         autoriser: set[str] = frozenset(), interdire: set[str] = frozenset(),
                         preferences: dict[str, str | None] | None = None,
                         etiqueter: set[str] = frozenset(), desetiqueter: set[str] = frozenset()) -> int:
    """Modifie le profil d'une application, puis invalide ses profils en cache. Renvoie le nombre de clés concernées."""
    if comptes.lire_application(ctx.db, app_id) is None:
        raise KeyError(f"application inconnue : {app_id}")
    if quota_par_minute is not None:
        comptes.changer_quota(ctx.db, app_id, quota_par_minute)
    if autoriser:
        comptes.autoriser_modeles(ctx.db, app_id, set(autoriser))
    if interdire:
        comptes.interdire_modeles(ctx.db, app_id, set(interdire))
    for nom, valeur in (preferences or {}).items():
        if valeur is None:
            comptes.retirer_preference(ctx.db, app_id, nom)
        else:
            comptes.definir_preference(ctx.db, app_id, nom, valeur)
    if etiqueter:
        comptes.ajouter_etiquettes(ctx.db, app_id, set(etiqueter))
    if desetiqueter:
        comptes.retirer_etiquettes(ctx.db, app_id, set(desetiqueter))
    return _oublier_les_profils(ctx, app_id)


def changer_budget(ctx: Contexte, equipe_id: str, budget_mensuel: Decimal) -> None:
    """Change le plafond mensuel d'une équipe : Cassandra, puis le plafond du mois en cours dans Redis."""
    comptes.changer_budget(ctx.db, equipe_id, Decimal(str(budget_mensuel)))
    mois = mois_de(maintenant())
    if controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois):
        controle.initialiser_budget(ctx.r, ctx.cles, equipe_id, mois, argent.en_micros(budget_mensuel))


# --- effacement (F28) ----------------------------------------------------------------------------

def effacer_application(ctx: Contexte, app_id: str, premier_jour: date, dernier_jour: date) -> dict:
    """Efface une application et toutes ses données sur une période.

    La dénormalisation a un prix : chaque copie doit être effacée, dans les deux bases.
    """
    application = comptes.lire_application(ctx.db, app_id)
    if application is None:
        raise KeyError(f"application inconnue : {app_id}")
    bilan = {"cles": 0, "appels": 0, "jours": 0}
    for empreinte in list(application.cles or ()):
        comptes.supprimer_cle(ctx.db, empreinte)
        controle.oublier_profil(ctx.r, ctx.cles, empreinte)
        bilan["cles"] += 1
    jour = premier_jour
    while jour <= dernier_jour:
        for session in journal.sessions_de_l_application(ctx.db, app_id, jour, 10_000):
            sessions.fermer(ctx.r, ctx.cles, session.session_id)          # état vivant de la session, s'il existe encore
        bilan["appels"] += journal.supprimer_journee(ctx.db, app_id, application.equipe_id, jour)
        ctx.r.zrem(ctx.cles.classement(classements.APPS_COUT, jour.isoformat()), app_id)
        bilan["jours"] += 1
        jour += timedelta(days=1)
    comptes.supprimer_application(ctx.db, app_id, application.equipe_id)
    ctx.r.delete(ctx.cles.app_modeles(app_id))
    # La dépense effacée du journal ne doit pas rester comptée dans Redis : on recalcule le budget du mois.
    aujourd_hui = maintenant().date()
    consultation.reconstruire_budget(ctx, application.equipe_id, mois_de(aujourd_hui), aujourd_hui)
    return bilan
