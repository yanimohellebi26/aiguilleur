"""Journal des appels, sessions et usage consolidé.

Tables : `appels_par_id`, `appels_par_application_jour`, `appels_par_modele_jour`,
`appels_par_session`, `sessions_par_application_jour`, `usage_par_equipe_mois`.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from cassandra.util import max_uuid_from_time, min_uuid_from_time

from ..connexions import Cassandra
from ..domaine import Appel

# --- écritures ---------------------------------------------------------------------------------
OUVRIR_APPEL = """
    INSERT INTO appels_par_id (appel_id, app_id, equipe_id, session_id, etape, tache, modele_demande,
                               statut, cout_estime, empreinte_requete, parametres)
    VALUES (?, ?, ?, ?, ?, ?, ?, 'en_cours', ?, ?, ?) USING TTL ?"""
CLORE_APPEL = """
    INSERT INTO appels_par_id (appel_id, app_id, equipe_id, session_id, etape, tache, modele_demande,
                               modele_servi, fournisseur_id, statut, tokens_entree, tokens_sortie, cout,
                               cout_estime, latence_ms, empreinte_requete, parametres, essais, erreur)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
ECRIRE_TEXTES = "UPDATE appels_par_id USING TTL ? SET prompt = ?, reponse = ? WHERE appel_id = ?"
INSERER_PAR_APPLICATION = """
    INSERT INTO appels_par_application_jour (app_id, jour, appel_id, session_id, modele_servi, statut,
                                             tokens_entree, tokens_sortie, cout, latence_ms)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
INSERER_PAR_MODELE = """
    INSERT INTO appels_par_modele_jour (modele_id, jour, statut, appel_id, app_id, tokens_entree,
                                        tokens_sortie, cout, latence_ms, erreur)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
INSERER_PAR_SESSION = """
    INSERT INTO appels_par_session (session_id, appel_id, etape, acteur, modele_servi, statut,
                                    tokens_entree, tokens_sortie, cout, latence_ms)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
RESUMER_SESSION = """
    INSERT INTO sessions_par_application_jour (app_id, jour, session_id, objet, etapes, tokens, cout, dernier_appel)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)"""

# --- lectures ----------------------------------------------------------------------------------
LIRE_APPEL = "SELECT * FROM appels_par_id WHERE appel_id = ?"
DUREE_RESTANTE_DU_TEXTE = "SELECT ttl(prompt) AS reste, writetime(statut) AS ecrit_le FROM appels_par_id WHERE appel_id = ?"
COLONNES_APPLICATION = "appel_id, session_id, modele_servi, statut, tokens_entree, tokens_sortie, cout, latence_ms"
APPELS_DE_L_APPLICATION = f"""
    SELECT {COLONNES_APPLICATION} FROM appels_par_application_jour WHERE app_id = ? AND jour = ? LIMIT ?"""
APPELS_ENTRE = f"""
    SELECT {COLONNES_APPLICATION} FROM appels_par_application_jour
    WHERE app_id = ? AND jour = ? AND appel_id >= ? AND appel_id <= ?"""
ERREURS_DE_L_APPLICATION = f"""
    SELECT {COLONNES_APPLICATION} FROM appels_par_application_jour
    WHERE app_id = ? AND jour = ? AND statut = 'erreur'"""
COMPTER_APPELS = "SELECT count(*) AS n FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"
JOURNEE_DE_L_APPLICATION = """
    SELECT modele_servi, statut, tokens_entree, tokens_sortie, cout, latence_ms
    FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"""
LIRE_APPEL_DE_L_APPLICATION = f"""
    SELECT {COLONNES_APPLICATION} FROM appels_par_application_jour
    WHERE app_id = ? AND jour = ? AND appel_id = ?"""
COLONNES_MODELE = "statut, appel_id, app_id, tokens_entree, tokens_sortie, cout, latence_ms, erreur"
APPELS_DU_MODELE = f"""
    SELECT {COLONNES_MODELE} FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ? LIMIT ?"""
APPELS_DU_MODELE_PAR_STATUT = f"""
    SELECT {COLONNES_MODELE} FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ? AND statut = ? LIMIT ?"""
ETAPES_DE_LA_SESSION = """
    SELECT appel_id, etape, acteur, modele_servi, statut, tokens_entree, tokens_sortie, cout, latence_ms
    FROM appels_par_session WHERE session_id = ?"""
SESSIONS_DE_L_APPLICATION = """
    SELECT session_id, objet, etapes, tokens, cout, dernier_appel
    FROM sessions_par_application_jour WHERE app_id = ? AND jour = ? LIMIT ?"""

# --- usage consolidé ---------------------------------------------------------------------------
ECRIRE_USAGE = """
    INSERT INTO usage_par_equipe_mois (equipe_id, mois, jour, app_id, modele_id, appels, appels_cache,
                                       erreurs, tokens_entree, tokens_sortie, cout, duree_totale)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
COLONNES_USAGE = "jour, app_id, modele_id, appels, appels_cache, erreurs, tokens_entree, tokens_sortie, cout, duree_totale"
USAGE_DU_MOIS = f"SELECT {COLONNES_USAGE} FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ?"
USAGE_DU_JOUR = f"SELECT {COLONNES_USAGE} FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ? AND jour = ?"
USAGE_ENTRE = f"""
    SELECT {COLONNES_USAGE} FROM usage_par_equipe_mois
    WHERE equipe_id = ? AND mois = ? AND jour >= ? AND jour <= ?"""
USAGE_DE_L_APPLICATION = f"""
    SELECT {COLONNES_USAGE} FROM usage_par_equipe_mois
    WHERE equipe_id = ? AND mois = ? AND jour = ? AND app_id = ?"""

# --- suppressions ------------------------------------------------------------------------------
SUPPRIMER_APPEL = "DELETE FROM appels_par_id WHERE appel_id = ?"
SUPPRIMER_JOURNEE = "DELETE FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"
SUPPRIMER_APPEL_DU_MODELE = """
    DELETE FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ? AND statut = ? AND appel_id = ?"""
SUPPRIMER_SESSION = "DELETE FROM appels_par_session WHERE session_id = ?"
SUPPRIMER_SESSIONS_DU_JOUR = "DELETE FROM sessions_par_application_jour WHERE app_id = ? AND jour = ?"
SUPPRIMER_USAGE = """
    DELETE FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ? AND jour = ? AND app_id = ?"""
IDENTIFIANTS_DE_LA_JOURNEE = """
    SELECT appel_id, session_id, modele_servi, statut FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"""


# --- écritures ---------------------------------------------------------------------------------

def ouvrir_appel(db: Cassandra, a: Appel, duree_de_vie: int) -> None:
    """Écrit l'intention avant de solliciter le fournisseur.

    La ligne porte une durée de vie : si la passerelle s'arrête et que personne ne vient la
    confirmer, elle disparaît seule.
    """
    db.executer(OUVRIR_APPEL, [a.appel_id, a.app_id, a.equipe_id, a.session_id, a.etape, a.tache,
                               a.modele_demande, a.cout_estime, a.empreinte_requete, a.parametres, duree_de_vie])


def parametres_par_id(a: Appel) -> list:
    return [a.appel_id, a.app_id, a.equipe_id, a.session_id, a.etape, a.tache, a.modele_demande,
            a.modele_servi, a.fournisseur_id, a.statut, a.tokens_entree, a.tokens_sortie, a.cout,
            a.cout_estime, a.latence_ms, a.empreinte_requete, a.parametres, a.essais, a.erreur]


def parametres_par_application(a: Appel) -> list:
    return [a.app_id, a.jour, a.appel_id, a.session_id, a.modele, a.statut, a.tokens_entree,
            a.tokens_sortie, a.cout, a.latence_ms]


def parametres_par_modele(a: Appel) -> list:
    return [a.modele, a.jour, a.statut, a.appel_id, a.app_id, a.tokens_entree, a.tokens_sortie,
            a.cout, a.latence_ms, a.erreur]


def parametres_par_session(a: Appel) -> list:
    return [a.session_id, a.appel_id, a.etape, a.acteur, a.modele, a.statut, a.tokens_entree,
            a.tokens_sortie, a.cout, a.latence_ms]


def clore_appel(db: Cassandra, a: Appel, duree_de_vie_du_texte: int, s_arreter_avant_la_fin: bool = False) -> int:
    """Consigne l'issue d'un appel dans toutes les tables du journal. Renvoie le nombre d'écritures.

    Chaque écriture est une insertion par clé primaire complète : rejouer la fonction pour le
    même appel réécrit les mêmes lignes, sans doublon.
    La ligne de `appels_par_id` est écrite en dernier : tant que son statut est « en_cours »,
    la consignation n'est pas terminée ; dès qu'il est définitif, toutes les autres tables le sont.
    """
    db.executer(INSERER_PAR_APPLICATION, parametres_par_application(a))
    ecritures = 1
    if a.modele:
        db.executer(INSERER_PAR_MODELE, parametres_par_modele(a))
        ecritures += 1
    if a.session_id:
        db.executer(INSERER_PAR_SESSION, parametres_par_session(a))
        ecritures += 1
    if s_arreter_avant_la_fin:                 # pour l'étude des interruptions : consignation à moitié faite
        return ecritures
    db.executer(CLORE_APPEL, parametres_par_id(a))
    ecritures += 1
    if duree_de_vie_du_texte > 0 and (a.prompt or a.reponse):
        # Le texte seul reçoit une durée de vie ; les autres colonnes de la ligne restent.
        db.executer(ECRIRE_TEXTES, [duree_de_vie_du_texte, a.prompt, a.reponse, a.appel_id])
        ecritures += 1
    return ecritures


def resumer_session(db: Cassandra, app_id: str, session_id: uuid.UUID, jour: date, objet: str | None,
                    etapes: int, tokens: int, cout: Decimal, dernier_appel: datetime) -> None:
    """Réécrit la ligne de résumé de la session (une ligne par session, rangée au jour de son ouverture)."""
    db.executer(RESUMER_SESSION, [app_id, jour, session_id, objet, etapes, tokens, cout, dernier_appel])


# --- lectures ----------------------------------------------------------------------------------

def lire_appel(db: Cassandra, appel_id: uuid.UUID):
    return db.executer(LIRE_APPEL, [appel_id]).one()


def duree_restante_du_texte(db: Cassandra, appel_id: uuid.UUID) -> int | None:
    ligne = db.executer(DUREE_RESTANTE_DU_TEXTE, [appel_id]).one()
    return ligne.reste if ligne else None


def appels_de_l_application(db: Cassandra, app_id: str, jour: date, limite: int = 20) -> list:
    """Les appels d'une application pour un jour : une seule partition, déjà triée du plus récent au plus ancien."""
    return list(db.executer(APPELS_DE_L_APPLICATION, [app_id, jour, limite]))


def derniers_appels(db: Cassandra, app_id: str, n: int = 20, depuis: date | None = None,
                    jours_max: int = 7) -> list:
    """Les n derniers appels, quel que soit le jour.

    Conséquence du découpage par jour : s'il n'y a pas assez d'appels aujourd'hui, il faut lire
    aussi la partition de la veille, et ainsi de suite (une requête par jour remonté).
    """
    jour = depuis or datetime.now(timezone.utc).date()
    resultat: list = []
    for _ in range(jours_max):
        resultat += appels_de_l_application(db, app_id, jour, n - len(resultat))
        if len(resultat) >= n:
            break
        jour -= timedelta(days=1)
    return resultat


def appels_entre(db: Cassandra, app_id: str, debut: datetime, fin: datetime) -> list:
    """Les appels d'une application entre deux instants du même jour (intervalle sur la colonne de clustering)."""
    return list(db.executer(APPELS_ENTRE, [app_id, debut.date(), min_uuid_from_time(debut.timestamp()),
                                           max_uuid_from_time(fin.timestamp())]))


def lire_appel_de_l_application(db: Cassandra, app_id: str, jour: date, appel_id: uuid.UUID):
    """Une ligne précise de la partition du jour, par sa clé primaire complète."""
    return db.executer(LIRE_APPEL_DE_L_APPLICATION, [app_id, jour, appel_id]).one()


def erreurs_de_l_application(db: Cassandra, app_id: str, jour: date) -> list:
    """Les appels en erreur d'une application pour un jour : index secondaire consulté dans une seule partition."""
    return list(db.executer(ERREURS_DE_L_APPLICATION, [app_id, jour]))


def compter_appels(db: Cassandra, app_id: str, jour: date) -> int:
    return db.executer(COMPTER_APPELS, [app_id, jour]).one().n


def journee_de_l_application(db: Cassandra, app_id: str, jour: date) -> list:
    """Toute la partition du jour, pour la consolidation de l'usage."""
    return list(db.executer(JOURNEE_DE_L_APPLICATION, [app_id, jour]))


def appels_du_modele(db: Cassandra, modele_id: str, jour: date, statut: str | None = None,
                     limite: int = 20) -> list:
    """Les appels d'un modèle pour un jour ; avec un statut, un seul intervalle contigu de la partition."""
    if statut:
        return list(db.executer(APPELS_DU_MODELE_PAR_STATUT, [modele_id, jour, statut, limite]))
    return list(db.executer(APPELS_DU_MODELE, [modele_id, jour, limite]))


def etapes_de_la_session(db: Cassandra, session_id: uuid.UUID) -> list:
    """Les étapes d'une session, dans l'ordre chronologique (ordre de clustering de la table)."""
    return list(db.executer(ETAPES_DE_LA_SESSION, [session_id]))


def sessions_de_l_application(db: Cassandra, app_id: str, jour: date, limite: int = 20) -> list:
    return list(db.executer(SESSIONS_DE_L_APPLICATION, [app_id, jour, limite]))


# --- usage consolidé ---------------------------------------------------------------------------

def ecrire_usage(db: Cassandra, equipe_id: str, mois: str, jour: date, app_id: str, modele_id: str,
                 appels: int, appels_cache: int, erreurs: int, tokens_entree: int, tokens_sortie: int,
                 cout: Decimal, duree_totale: int) -> None:
    """Écrit (ou réécrit) le total d'une journée pour un couple application-modèle."""
    db.executer(ECRIRE_USAGE, [equipe_id, mois, jour, app_id, modele_id, appels, appels_cache, erreurs,
                               tokens_entree, tokens_sortie, cout, duree_totale])


def usage_de_l_equipe(db: Cassandra, equipe_id: str, mois: str, jour: date | None = None,
                      debut: date | None = None, fin: date | None = None) -> list:
    """Usage d'une équipe : tout le mois, un jour précis, ou une plage de jours du même mois."""
    if jour:
        return list(db.executer(USAGE_DU_JOUR, [equipe_id, mois, jour]))
    if debut and fin:
        return list(db.executer(USAGE_ENTRE, [equipe_id, mois, debut, fin]))
    return list(db.executer(USAGE_DU_MOIS, [equipe_id, mois]))


def usage_de_l_application(db: Cassandra, equipe_id: str, mois: str, jour: date, app_id: str) -> list:
    return list(db.executer(USAGE_DE_L_APPLICATION, [equipe_id, mois, jour, app_id]))


# --- suppressions ------------------------------------------------------------------------------

def supprimer_journee(db: Cassandra, app_id: str, equipe_id: str, jour: date) -> int:
    """Efface tout ce que le journal garde d'une application pour un jour. Renvoie le nombre d'appels effacés.

    Les données étant dupliquées dans plusieurs tables, il faut d'abord lire les identifiants
    dans la partition du jour, puis effacer chaque copie ; la partition elle-même part en dernier.
    """
    lignes = list(db.executer(IDENTIFIANTS_DE_LA_JOURNEE, [app_id, jour]))
    sessions = set()
    for ligne in lignes:
        db.executer(SUPPRIMER_APPEL, [ligne.appel_id])
        if ligne.modele_servi:
            db.executer(SUPPRIMER_APPEL_DU_MODELE, [ligne.modele_servi, jour, ligne.statut, ligne.appel_id])
        if ligne.session_id:
            sessions.add(ligne.session_id)
    for session_id in sessions:
        db.executer(SUPPRIMER_SESSION, [session_id])
    db.executer(SUPPRIMER_SESSIONS_DU_JOUR, [app_id, jour])
    db.executer(SUPPRIMER_USAGE, [equipe_id, f"{jour.year:04d}-{jour.month:02d}", jour, app_id])
    db.executer(SUPPRIMER_JOURNEE, [app_id, jour])
    return len(lignes)
