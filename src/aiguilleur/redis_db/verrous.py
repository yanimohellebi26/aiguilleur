"""Réservation exclusive avec expiration : un seul titulaire à la fois, pour une durée bornée.

    verrou   STRING  …:verrou:<nom>   valeur = identité du titulaire ; SET … NX EX
"""

from __future__ import annotations

import redis

from .cles import Cles


def prendre(r: redis.Redis, cles: Cles, nom: str, titulaire: str, duree: int) -> bool:
    """Prend le verrou s'il est libre. NX : une réservation existante n'est jamais écrasée."""
    return bool(r.set(cles.verrou(nom), titulaire, nx=True, ex=duree))


def titulaire(r: redis.Redis, cles: Cles, nom: str) -> tuple[str | None, int]:
    """(titulaire actuel, secondes restantes)."""
    return r.get(cles.verrou(nom)), r.ttl(cles.verrou(nom))


def rendre(r: redis.Redis, cles: Cles, nom: str, titulaire: str) -> bool:
    """Rend le verrou, seulement s'il nous appartient encore.

    Si notre réservation a expiré et qu'un autre client a pris le verrou, un simple DEL
    supprimerait SA réservation. On vérifie donc la valeur sous WATCH avant de supprimer.
    """
    cle = cles.verrou(nom)
    with r.pipeline() as t:
        try:
            t.watch(cle)
            if t.get(cle) != titulaire:
                t.unwatch()
                return False
            t.multi()
            t.delete(cle)
            t.execute()
            return True
        except redis.WatchError:
            return False
