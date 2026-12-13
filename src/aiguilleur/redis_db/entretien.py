"""Outils d'entretien de l'instance Redis : inventaire et purge des clés du projet.

Ces deux fonctions parcourent l'espace de clés avec SCAN. Elles servent à l'exploitation et aux
démonstrations (voir ce que contient Redis, repartir d'une instance vide) : aucun besoin métier
ne passe par elles. SCAN avance par petits lots et ne bloque pas le serveur, contrairement à KEYS.
"""

from __future__ import annotations

from collections import Counter

import redis

from .cles import Cles


def famille(cle: str, prefixe: str) -> str:
    """La famille d'une clé : son nom sans le préfixe ni les identifiants (`aiguilleur:cle:9f…` → `cle:<…>`)."""
    morceaux = cle[len(prefixe) + 1:].split(":")
    if morceaux[0] == "idx":
        return "idx:modeles:" + (morceaux[2] if len(morceaux) == 3 else f"{morceaux[2]}:<…>")
    if morceaux[0] in ("appels", "sessions", "recents"):
        return ":".join(morceaux)
    if morceaux[0] in ("cache", "stats", "classement", "simulation"):
        return f"{morceaux[0]}:{morceaux[1]}:<…>"
    if morceaux[0] == "quota" and morceaux[1] == "glissant":
        return "quota:glissant:<…>"
    return f"{morceaux[0]}:<…>" + (":" + morceaux[-1] if len(morceaux) > 2 and morceaux[0] in ("session", "app", "fournisseur") else "")


def inventaire(r: redis.Redis, cles: Cles) -> list[tuple[str, str, int]]:
    """(famille de clés, type Redis, nombre de clés), pour toutes les clés du projet."""
    compte: Counter = Counter()
    types: dict[str, str] = {}
    for cle in r.scan_iter(match=f"{cles.p}:*", count=500):
        f = famille(cle, cles.p)
        compte[f] += 1
        if f not in types:
            types[f] = r.type(cle)
    return [(f, types[f], n) for f, n in sorted(compte.items())]


def vider(r: redis.Redis, cles: Cles) -> int:
    """Supprime toutes les clés du projet, et elles seules (pas de suppression globale). Renvoie leur nombre."""
    supprimees, lot = 0, []
    for cle in r.scan_iter(match=f"{cles.p}:*", count=500):
        lot.append(cle)
        if len(lot) >= 500:
            supprimees += r.unlink(*lot)
            lot = []
    if lot:
        supprimees += r.unlink(*lot)
    return supprimees
