"""Mesures répétées : chronométrage, statistiques robustes, enregistrement des résultats.

Une mesure isolée ne dit rien : un ramasse-miettes, une écriture disque ou un autre processus
suffit à la fausser. Chaque durée du rapport est donc la médiane d'au moins trente répétitions,
accompagnée du 95e centile ; les premières exécutions (échauffement : connexions, requêtes
préparées, caches du système) sont écartées.
"""

from __future__ import annotations

import csv
import math
import statistics
import time
from pathlib import Path

from ..config import RACINE

RESULTATS = RACINE / "resultats"
FIGURES = RESULTATS / "figures"


def chronometrer(fonction, repetitions: int = 50, echauffement: int = 5) -> list[float]:
    """Durées d'exécution de `fonction`, en millisecondes (les exécutions d'échauffement sont écartées)."""
    for _ in range(echauffement):
        fonction()
    durees = []
    for _ in range(repetitions):
        debut = time.perf_counter()
        fonction()
        durees.append((time.perf_counter() - debut) * 1000)
    return durees


def centile(valeurs: list[float], q: float) -> float:
    """Centile par rang le plus proche : la plus petite valeur telle que q % des mesures lui sont inférieures ou égales."""
    triees = sorted(valeurs)
    return triees[max(0, math.ceil(q / 100 * len(triees)) - 1)]


def resume(durees: list[float], decimales: int = 3) -> dict:
    """Médiane, 95e centile, moyenne et extrêmes d'une série de durées (ms)."""
    return {"n": len(durees), "mediane_ms": round(statistics.median(durees), decimales),
            "p95_ms": round(centile(durees, 95), decimales), "moyenne_ms": round(statistics.fmean(durees), decimales),
            "min_ms": round(min(durees), decimales), "max_ms": round(max(durees), decimales)}


def ecrire_csv(nom: str, lignes: list[dict]) -> Path:
    """Enregistre un tableau de résultats dans `resultats/<nom>.csv` (une ligne par configuration mesurée)."""
    RESULTATS.mkdir(parents=True, exist_ok=True)
    chemin = RESULTATS / f"{nom}.csv"
    colonnes: list[str] = []
    for ligne in lignes:
        colonnes += [c for c in ligne if c not in colonnes]
    with chemin.open("w", newline="", encoding="utf-8") as fichier:
        ecrivain = csv.DictWriter(fichier, fieldnames=colonnes)
        ecrivain.writeheader()
        ecrivain.writerows(lignes)
    return chemin


def ms(valeur: float) -> str:
    """Une durée en millisecondes, écrite à la française : 0,42 ms ; 12,3 ms ; 1 250 ms."""
    if valeur >= 100:
        return f"{valeur:,.0f} ms".replace(",", " ")
    if valeur >= 10:
        return f"{valeur:.1f} ms".replace(".", ",")
    return f"{valeur:.2f} ms".replace(".", ",")


def milliers(valeur: int) -> str:
    """Un entier avec une espace entre les milliers : 10 000."""
    return f"{valeur:,}".replace(",", " ")
