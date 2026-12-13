"""Catalogue : fournisseurs et modèles (tables `fournisseurs`, `modeles`, `modeles_par_fournisseur`)."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ..connexions import Cassandra
from ..domaine import Modele, Tarif

# --- fournisseurs -----------------------------------------------------------------------------
INSERER_FOURNISSEUR = "INSERT INTO fournisseurs JSON ?"
LISTER_FOURNISSEURS = "SELECT fournisseur_id, nom, region, statut, site FROM fournisseurs"
LIRE_FOURNISSEUR = "SELECT fournisseur_id, nom, region, statut, site FROM fournisseurs WHERE fournisseur_id = ?"

# --- modèles : la fiche et sa copie par fournisseur -------------------------------------------
INSERER_MODELE = """
    INSERT INTO modeles (modele_id, fournisseur_id, nom, version, statut, taches, fenetre_contexte,
                         sortie_max, qualite, tarif, secours, ajoute_le)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
INSERER_MODELE_PAR_FOURNISSEUR = """
    INSERT INTO modeles_par_fournisseur (fournisseur_id, modele_id, nom, statut, taches, tarif)
    VALUES (?, ?, ?, ?, ?, ?)"""
LIRE_MODELE = "SELECT * FROM modeles WHERE modele_id = ?"
TOUS_LES_MODELES = "SELECT * FROM modeles"
MODELES_DU_FOURNISSEUR = """
    SELECT modele_id, nom, statut, taches, tarif FROM modeles_par_fournisseur WHERE fournisseur_id = ?"""

# --- modifications ----------------------------------------------------------------------------
CHANGER_TARIF = "UPDATE modeles USING TIMESTAMP ? SET tarif = ? WHERE modele_id = ?"
CHANGER_TARIF_PAR_FOURNISSEUR = """
    UPDATE modeles_par_fournisseur USING TIMESTAMP ? SET tarif = ? WHERE fournisseur_id = ? AND modele_id = ?"""
DATE_DU_TARIF = "SELECT tarif, writetime(tarif) AS ecrit_le FROM modeles WHERE modele_id = ?"
CHANGER_STATUT = "UPDATE modeles SET statut = ? WHERE modele_id = ?"
CHANGER_STATUT_PAR_FOURNISSEUR = """
    UPDATE modeles_par_fournisseur SET statut = ? WHERE fournisseur_id = ? AND modele_id = ?"""
CHANGER_VERSION = "UPDATE modeles SET version = ? WHERE modele_id = ?"
AJOUTER_TACHES = "UPDATE modeles SET taches = taches + ? WHERE modele_id = ?"
RETIRER_TACHES = "UPDATE modeles SET taches = taches - ? WHERE modele_id = ?"
AJOUTER_TACHES_PAR_FOURNISSEUR = """
    UPDATE modeles_par_fournisseur SET taches = taches + ? WHERE fournisseur_id = ? AND modele_id = ?"""
RETIRER_TACHES_PAR_FOURNISSEUR = """
    UPDATE modeles_par_fournisseur SET taches = taches - ? WHERE fournisseur_id = ? AND modele_id = ?"""
DEFINIR_SECOURS = "UPDATE modeles SET secours = ? WHERE modele_id = ?"
AJOUTER_SECOURS = "UPDATE modeles SET secours = secours + ? WHERE modele_id = ?"
REMPLACER_SECOURS = "UPDATE modeles SET secours[?] = ? WHERE modele_id = ?"
SUPPRIMER_MODELE = "DELETE FROM modeles WHERE modele_id = ?"
SUPPRIMER_MODELE_PAR_FOURNISSEUR = "DELETE FROM modeles_par_fournisseur WHERE fournisseur_id = ? AND modele_id = ?"


def microsecondes(instant: datetime | None = None) -> int:
    """Horodatage d'écriture Cassandra : microsecondes depuis 1970."""
    instant = instant or datetime.now(timezone.utc)
    return int(instant.timestamp() * 1_000_000)


# --- fournisseurs -----------------------------------------------------------------------------

def inserer_fournisseur(db: Cassandra, fournisseur: dict) -> None:
    """Le catalogue arrive en JSON : la ligne est insérée telle quelle (INSERT … JSON)."""
    db.executer(INSERER_FOURNISSEUR, [json.dumps(fournisseur, ensure_ascii=False)])


def lister_fournisseurs(db: Cassandra) -> list:
    """Lecture complète d'une table de quelques lignes : réservée à l'administration."""
    return sorted(db.executer(LISTER_FOURNISSEURS), key=lambda f: f.fournisseur_id)


def lire_fournisseur(db: Cassandra, fournisseur_id: str):
    return db.executer(LIRE_FOURNISSEUR, [fournisseur_id]).one()


# --- modèles ----------------------------------------------------------------------------------

def enregistrer_modele(db: Cassandra, m: Modele) -> None:
    """Un modèle s'écrit dans deux tables : la fiche, et la liste de son fournisseur."""
    db.executer(INSERER_MODELE, [m.modele_id, m.fournisseur_id, m.nom, m.version, m.statut, m.taches,
                                 m.fenetre_contexte, m.sortie_max, m.qualite, m.tarif, m.secours, m.ajoute_le])
    db.executer(INSERER_MODELE_PAR_FOURNISSEUR, [m.fournisseur_id, m.modele_id, m.nom, m.statut, m.taches, m.tarif])


def lire_modele(db: Cassandra, modele_id: str) -> Modele | None:
    ligne = db.executer(LIRE_MODELE, [modele_id]).one()
    return Modele.depuis_ligne(ligne) if ligne else None


def tous_les_modeles(db: Cassandra) -> list[Modele]:
    """Parcours complet du catalogue : sert uniquement à reconstruire les index Redis."""
    return sorted((Modele.depuis_ligne(l) for l in db.executer(TOUS_LES_MODELES)), key=lambda m: m.modele_id)


def modeles_du_fournisseur(db: Cassandra, fournisseur_id: str) -> list:
    return list(db.executer(MODELES_DU_FOURNISSEUR, [fournisseur_id]))


def changer_tarif(db: Cassandra, m: Modele, tarif: Tarif, effet: datetime | None = None) -> int:
    """Remplace le tarif dans les deux tables.

    L'écriture porte la date d'effet comme horodatage (USING TIMESTAMP) : si deux changements
    arrivent dans le désordre, c'est le plus récent par sa date d'effet qui reste.
    """
    horodatage = microsecondes(effet)
    db.executer(CHANGER_TARIF, [horodatage, tarif, m.modele_id])
    db.executer(CHANGER_TARIF_PAR_FOURNISSEUR, [horodatage, tarif, m.fournisseur_id, m.modele_id])
    return horodatage


def date_du_tarif(db: Cassandra, modele_id: str) -> tuple[Tarif, datetime] | None:
    """Depuis quand le tarif courant est-il en vigueur ? writetime() le dit sans colonne dédiée."""
    ligne = db.executer(DATE_DU_TARIF, [modele_id]).one()
    if ligne is None or ligne.tarif is None:
        return None
    tarif = Tarif(ligne.tarif.prix_entree, ligne.tarif.prix_sortie, ligne.tarif.devise)
    return tarif, datetime.fromtimestamp(ligne.ecrit_le / 1_000_000, tz=timezone.utc)


def changer_statut(db: Cassandra, m: Modele, statut: str) -> None:
    db.executer(CHANGER_STATUT, [statut, m.modele_id])
    db.executer(CHANGER_STATUT_PAR_FOURNISSEUR, [statut, m.fournisseur_id, m.modele_id])


def changer_version(db: Cassandra, modele_id: str, version: str) -> None:
    db.executer(CHANGER_VERSION, [version, modele_id])


def ajouter_taches(db: Cassandra, m: Modele, taches: set[str]) -> None:
    """Ajout dans un SET : aucune lecture préalable, un doublon est simplement ignoré."""
    db.executer(AJOUTER_TACHES, [taches, m.modele_id])
    db.executer(AJOUTER_TACHES_PAR_FOURNISSEUR, [taches, m.fournisseur_id, m.modele_id])


def retirer_taches(db: Cassandra, m: Modele, taches: set[str]) -> None:
    db.executer(RETIRER_TACHES, [taches, m.modele_id])
    db.executer(RETIRER_TACHES_PAR_FOURNISSEUR, [taches, m.fournisseur_id, m.modele_id])


def definir_secours(db: Cassandra, modele_id: str, secours: list[str]) -> None:
    """Remplace toute la liste de repli (LIST : l'ordre d'essai compte)."""
    db.executer(DEFINIR_SECOURS, [secours, modele_id])


def ajouter_secours(db: Cassandra, modele_id: str, modele_de_repli: str) -> None:
    """Ajoute un modèle en fin de liste de repli."""
    db.executer(AJOUTER_SECOURS, [[modele_de_repli], modele_id])


def remplacer_secours(db: Cassandra, modele_id: str, rang: int, modele_de_repli: str) -> None:
    """Remplace l'élément de rang donné (0 = premier repli)."""
    db.executer(REMPLACER_SECOURS, [rang, modele_de_repli, modele_id])


def supprimer_modele(db: Cassandra, m: Modele) -> None:
    db.executer(SUPPRIMER_MODELE, [m.modele_id])
    db.executer(SUPPRIMER_MODELE_PAR_FOURNISSEUR, [m.fournisseur_id, m.modele_id])
