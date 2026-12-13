"""Consolidation de l'usage : totaux par jour, application et modèle, calculés à partir du journal.

Cassandra n'offre ici ni compteur ni agrégat de groupe : le total d'une journée est calculé par
l'application, en lisant la partition du jour de chaque application, puis écrit dans
`usage_par_equipe_mois`. L'opération recalcule tout et réécrit les mêmes clés primaires : on peut
la relancer autant de fois que l'on veut (après un arrêt, après une correction) sans rien fausser.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from ..cassandra_db import comptes, journal
from ..connexions import Contexte
from ..domaine import CACHE, ERREUR, mois_de


def consolider_jour(ctx: Contexte, jour: date, equipes: list[str] | None = None) -> dict:
    """Recalcule et réécrit l'usage d'une journée. Renvoie un bilan (lignes écrites, appels, coût)."""
    bilan = {"jour": jour.isoformat(), "lignes": 0, "appels": 0, "cout": Decimal(0)}
    for equipe_id in equipes or [e.equipe_id for e in comptes.lister_equipes(ctx.db)]:
        for application in comptes.applications_de_l_equipe(ctx.db, equipe_id):
            totaux: dict[str, dict] = defaultdict(lambda: {"appels": 0, "cache": 0, "erreurs": 0, "entree": 0,
                                                           "sortie": 0, "cout": Decimal(0), "duree": 0})
            for ligne in journal.journee_de_l_application(ctx.db, application.app_id, jour):
                t = totaux[ligne.modele_servi or "(aucun)"]
                t["appels"] += 1
                t["cache"] += ligne.statut == CACHE
                t["erreurs"] += ligne.statut == ERREUR
                t["entree"] += ligne.tokens_entree or 0
                t["sortie"] += ligne.tokens_sortie or 0
                t["cout"] += ligne.cout or Decimal(0)
                t["duree"] += ligne.latence_ms or 0
            for modele_id, t in totaux.items():
                journal.ecrire_usage(ctx.db, equipe_id, mois_de(jour), jour, application.app_id, modele_id,
                                     t["appels"], t["cache"], t["erreurs"], t["entree"], t["sortie"], t["cout"],
                                     t["duree"])
                bilan["lignes"] += 1
                bilan["appels"] += t["appels"]
                bilan["cout"] += t["cout"]
    return bilan
