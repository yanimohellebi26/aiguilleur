"""Équipes, applications et clés d'API (tables `equipes`, `applications`, `applications_par_equipe`, `cles_api`)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from ..connexions import Cassandra

# --- équipes ----------------------------------------------------------------------------------
INSERER_EQUIPE = """
    INSERT INTO equipes (equipe_id, nom, responsable, budget_mensuel, creee_le) VALUES (?, ?, ?, ?, ?)"""
LIRE_EQUIPE = "SELECT equipe_id, nom, responsable, budget_mensuel, creee_le FROM equipes WHERE equipe_id = ?"
LISTER_EQUIPES = "SELECT equipe_id, nom, responsable, budget_mensuel, creee_le FROM equipes"
CHANGER_BUDGET = "UPDATE equipes SET budget_mensuel = ? WHERE equipe_id = ?"

# --- applications : le profil et sa copie par équipe -------------------------------------------
INSERER_APPLICATION = """
    INSERT INTO applications (app_id, equipe_id, nom, type, statut, quota_par_minute, modeles_autorises,
                              preferences, etiquettes, creee_le)
    VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?)"""
INSERER_APPLICATION_PAR_EQUIPE = """
    INSERT INTO applications_par_equipe (equipe_id, app_id, nom, type, statut) VALUES (?, ?, ?, ?, 'active')"""
LIRE_APPLICATION = "SELECT * FROM applications WHERE app_id = ?"
APPLICATIONS_DE_L_EQUIPE = "SELECT app_id, nom, type, statut FROM applications_par_equipe WHERE equipe_id = ?"
CHANGER_QUOTA = "UPDATE applications SET quota_par_minute = ? WHERE app_id = ?"

# --- collections du profil ---------------------------------------------------------------------
AUTORISER_MODELES = "UPDATE applications SET modeles_autorises = modeles_autorises + ? WHERE app_id = ?"
INTERDIRE_MODELES = "UPDATE applications SET modeles_autorises = modeles_autorises - ? WHERE app_id = ?"
DEFINIR_PREFERENCE = "UPDATE applications SET preferences[?] = ? WHERE app_id = ?"
RETIRER_PREFERENCE = "DELETE preferences[?] FROM applications WHERE app_id = ?"
AJOUTER_ETIQUETTES = "UPDATE applications SET etiquettes = etiquettes + ? WHERE app_id = ?"
RETIRER_ETIQUETTES = "UPDATE applications SET etiquettes = etiquettes - ? WHERE app_id = ?"

# --- clés d'API --------------------------------------------------------------------------------
INSERER_CLE = """
    INSERT INTO cles_api (empreinte, app_id, equipe_id, libelle, statut, creee_le)
    VALUES (?, ?, ?, ?, 'active', ?)"""
RATTACHER_CLE = "UPDATE applications SET cles = cles + ? WHERE app_id = ?"
DETACHER_CLE = "UPDATE applications SET cles = cles - ? WHERE app_id = ?"
LIRE_CLE = "SELECT empreinte, app_id, equipe_id, libelle, statut, creee_le, revoquee_le FROM cles_api WHERE empreinte = ?"
REVOQUER_CLE = "UPDATE cles_api SET statut = 'revoquee', revoquee_le = ? WHERE empreinte = ?"

# --- suppressions ------------------------------------------------------------------------------
SUPPRIMER_CLE = "DELETE FROM cles_api WHERE empreinte = ?"
SUPPRIMER_APPLICATION = "DELETE FROM applications WHERE app_id = ?"
SUPPRIMER_APPLICATION_PAR_EQUIPE = "DELETE FROM applications_par_equipe WHERE equipe_id = ? AND app_id = ?"


# --- équipes ----------------------------------------------------------------------------------

def enregistrer_equipe(db: Cassandra, equipe_id: str, nom: str, responsable: str, budget_mensuel: Decimal,
                       creee_le: datetime) -> None:
    db.executer(INSERER_EQUIPE, [equipe_id, nom, responsable, budget_mensuel, creee_le])


def lire_equipe(db: Cassandra, equipe_id: str):
    return db.executer(LIRE_EQUIPE, [equipe_id]).one()


def lister_equipes(db: Cassandra) -> list:
    """Lecture complète d'une table de quelques lignes : réservée à l'administration."""
    return sorted(db.executer(LISTER_EQUIPES), key=lambda e: e.equipe_id)


def changer_budget(db: Cassandra, equipe_id: str, budget_mensuel: Decimal) -> None:
    db.executer(CHANGER_BUDGET, [budget_mensuel, equipe_id])


# --- applications -----------------------------------------------------------------------------

def creer_application(db: Cassandra, app_id: str, equipe_id: str, nom: str, type_: str, quota_par_minute: int,
                      modeles_autorises: set[str], preferences: dict[str, str], etiquettes: set[str],
                      creee_le: datetime) -> None:
    """Une application s'écrit dans deux tables : son profil, et la liste de son équipe."""
    db.executer(INSERER_APPLICATION, [app_id, equipe_id, nom, type_, quota_par_minute, modeles_autorises,
                                      preferences, etiquettes, creee_le])
    db.executer(INSERER_APPLICATION_PAR_EQUIPE, [equipe_id, app_id, nom, type_])


def lire_application(db: Cassandra, app_id: str):
    return db.executer(LIRE_APPLICATION, [app_id]).one()


def applications_de_l_equipe(db: Cassandra, equipe_id: str) -> list:
    return list(db.executer(APPLICATIONS_DE_L_EQUIPE, [equipe_id]))


def changer_quota(db: Cassandra, app_id: str, quota_par_minute: int) -> None:
    db.executer(CHANGER_QUOTA, [quota_par_minute, app_id])


def autoriser_modeles(db: Cassandra, app_id: str, modeles: set[str]) -> None:
    db.executer(AUTORISER_MODELES, [modeles, app_id])


def interdire_modeles(db: Cassandra, app_id: str, modeles: set[str]) -> None:
    db.executer(INTERDIRE_MODELES, [modeles, app_id])


def definir_preference(db: Cassandra, app_id: str, nom: str, valeur: str) -> None:
    """Modifie une seule entrée de la MAP, sans lire ni réécrire les autres."""
    db.executer(DEFINIR_PREFERENCE, [nom, valeur, app_id])


def retirer_preference(db: Cassandra, app_id: str, nom: str) -> None:
    db.executer(RETIRER_PREFERENCE, [nom, app_id])


def ajouter_etiquettes(db: Cassandra, app_id: str, etiquettes: set[str]) -> None:
    db.executer(AJOUTER_ETIQUETTES, [etiquettes, app_id])


def retirer_etiquettes(db: Cassandra, app_id: str, etiquettes: set[str]) -> None:
    db.executer(RETIRER_ETIQUETTES, [etiquettes, app_id])


# --- clés d'API -------------------------------------------------------------------------------

def enregistrer_cle(db: Cassandra, empreinte: str, app_id: str, equipe_id: str, libelle: str,
                    creee_le: datetime) -> None:
    """Enregistre l'empreinte d'une clé et la rattache au profil de l'application."""
    db.executer(INSERER_CLE, [empreinte, app_id, equipe_id, libelle, creee_le])
    db.executer(RATTACHER_CLE, [{empreinte}, app_id])


def lire_cle(db: Cassandra, empreinte: str):
    return db.executer(LIRE_CLE, [empreinte]).one()


def revoquer_cle(db: Cassandra, empreinte: str, instant: datetime) -> None:
    db.executer(REVOQUER_CLE, [instant, empreinte])


# --- suppressions -----------------------------------------------------------------------------

def supprimer_cle(db: Cassandra, empreinte: str, app_id: str | None = None) -> None:
    """Supprime une clé ; avec `app_id`, la détache aussi du profil de l'application."""
    db.executer(SUPPRIMER_CLE, [empreinte])
    if app_id:
        db.executer(DETACHER_CLE, [{empreinte}, app_id])


def supprimer_application(db: Cassandra, app_id: str, equipe_id: str) -> None:
    db.executer(SUPPRIMER_APPLICATION, [app_id])
    db.executer(SUPPRIMER_APPLICATION_PAR_EQUIPE, [equipe_id, app_id])
