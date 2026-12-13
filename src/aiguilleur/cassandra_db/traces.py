"""Traces d'agents dans Cassandra : `spans_par_session` (l'arbre) et `spans_par_outil_jour` (diagnostic des outils)."""

from __future__ import annotations

import uuid
from datetime import date

from ..connexions import Cassandra

ECRIRE_SPAN = """
    INSERT INTO spans_par_session (session_id, span_id, parent_id, type, nom, acteur, statut, debut, duree_ms,
                                   appel_id, modele, tokens, cout, erreur, attributs)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
ECRIRE_TEXTES = "UPDATE spans_par_session USING TTL ? SET entree = ?, sortie = ? WHERE session_id = ? AND span_id = ?"
ECRIRE_OUTIL = """
    INSERT INTO spans_par_outil_jour (outil, jour, span_id, session_id, app_id, statut, duree_ms, erreur)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)"""
SPANS_DE_LA_SESSION = "SELECT * FROM spans_par_session WHERE session_id = ?"
APPELS_DE_L_OUTIL = """
    SELECT span_id, session_id, app_id, statut, duree_ms, erreur FROM spans_par_outil_jour
    WHERE outil = ? AND jour = ? LIMIT ?"""
SUPPRIMER_TRACE = "DELETE FROM spans_par_session WHERE session_id = ?"


def ecrire_span(db: Cassandra, s, duree_de_vie_textes: int, app_id: str | None = None) -> int:
    """Écrit un span terminé. Renvoie le nombre d'écritures (une à trois)."""
    db.executer(ECRIRE_SPAN, [s.session_id, s.span_id, s.parent_id, s.type, s.nom, s.acteur, s.statut, s.debut,
                              s.duree_ms, s.appel_id, s.modele, s.tokens, s.cout, s.erreur, s.attributs or None])
    ecritures = 1
    if s.entree or s.sortie:
        db.executer(ECRIRE_TEXTES, [duree_de_vie_textes, s.entree, s.sortie, s.session_id, s.span_id])
        ecritures += 1
    if s.type == "outil":
        db.executer(ECRIRE_OUTIL, [s.nom, s.debut.date(), s.span_id, s.session_id, app_id, s.statut, s.duree_ms, s.erreur])
        ecritures += 1
    return ecritures


def spans_de_la_session(db: Cassandra, session_id: uuid.UUID) -> list:
    return list(db.executer(SPANS_DE_LA_SESSION, [session_id]))


def appels_de_l_outil(db: Cassandra, outil: str, jour: date, limite: int = 50) -> list:
    return list(db.executer(APPELS_DE_L_OUTIL, [outil, jour, limite]))
