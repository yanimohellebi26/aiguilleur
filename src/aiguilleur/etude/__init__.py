"""Étude d'architecture distribuée : ce que deviennent les choix du projet sur plusieurs nœuds.

Le projet tourne sur un nœud Cassandra et un Redis. Les démonstrations de ce paquet montent, dans des
conteneurs jetables, ce qu'il faudrait en production — une grappe Cassandra de trois nœuds, des réplicas
Redis surveillés par Sentinel, un Redis Cluster — et y observent les mécanismes du cours appliqués aux
données du projet. Chaque module pose une question, décrit son protocole et ses limites, affiche ses
résultats et les écrit dans `resultats/`.

    ./aiguilleur etude D2          une démonstration
    ./aiguilleur etude toutes      les cinq, à la suite (une quinzaine de minutes)
"""

from __future__ import annotations

import importlib
import time

from .. import affichage as A
from ..config import RACINE

MODULES = {
    "D1": "d1_anneau",
    "D2": "d2_coherence",
    "D3": "d3_persistance",
    "D4": "d4_replication",
    "D5": "d5_cluster",
}


def lancer(noms: list[str], garder: bool = False) -> dict:
    """Exécute les démonstrations demandées. Les conteneurs sont retirés à la fin, sauf demande contraire."""
    from . import conteneurs
    resultats = {}
    try:
        for nom in noms:
            module = importlib.import_module(f"{__name__}.{MODULES[nom]}")
            debut = time.perf_counter()
            resultats[nom] = module.executer()
            fichiers = list(resultats[nom]["tables"].values()) + list(resultats[nom]["figures"])
            A.sous_titre(f"Fichiers écrits ({time.perf_counter() - debut:.0f} s)")
            for fichier in fichiers:
                A.note(str(fichier.relative_to(RACINE)))
    finally:
        if not garder:
            retires = conteneurs.tout_supprimer()
            A.note(f"{retires} conteneur(s) de l'étude retiré(s), réseau « {conteneurs.RESEAU} » supprimé.")
    return resultats
