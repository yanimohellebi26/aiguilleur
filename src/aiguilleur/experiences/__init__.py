"""Expériences : mesures répétées sur les deux bases, tableaux, fichiers CSV et figures.

Chaque module `eN_*.py` décrit une expérience : la question posée, le protocole, les limites.
Sa fonction `executer(ctx)` affiche les tableaux, enregistre les résultats dans `resultats/` et
renvoie les chemins des fichiers produits.

Les expériences ne touchent pas aux données du projet : elles travaillent sur un banc d'essai
(keyspace et base Redis à part, voir `banc.py`), créé au lancement et supprimé à la fin.
"""

from __future__ import annotations

import importlib
import time

from .. import affichage as A
from ..config import RACINE

MODULES = {"E1": "e1_cache", "E2": "e2_expiration", "E3": "e3_index", "E4": "e4_concurrence",
           "E5": "e5_coherence", "E6": "e6_modelisation"}


def lancer(noms: list[str]) -> dict:
    """Ouvre le banc d'essai, exécute les expériences demandées, ferme le banc. Renvoie leurs résultats."""
    from .banc import banc
    resultats = {}
    with banc("petit") as ctx:
        for nom in noms:
            module = importlib.import_module(f"{__name__}.{MODULES[nom]}")
            debut = time.perf_counter()
            resultats[nom] = module.executer(ctx)
            fichiers = list(resultats[nom]["tables"].values()) + list(resultats[nom]["figures"])
            A.sous_titre(f"Fichiers écrits ({time.perf_counter() - debut:.0f} s)")
            for fichier in fichiers:
                A.note(str(fichier.relative_to(RACINE)))
    return resultats
