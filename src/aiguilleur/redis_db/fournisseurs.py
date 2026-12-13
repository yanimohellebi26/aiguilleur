"""État de santé des fournisseurs : échecs consécutifs et suspension temporaire.

    échecs       STRING  …:fournisseur:<id>:echecs     compteur (INCR), remis à zéro au premier succès
    suspension   STRING  …:fournisseur:<id>:suspendu   posée par SET … NX EX : se lève seule à l'expiration
    panne        STRING  …:simulation:panne:<id>       commande de la simulation, pas une donnée métier
"""

from __future__ import annotations

import redis

from .cles import Cles
from .commandes import incr

FENETRE_ECHECS = 60


def reste_de_suspension(r: redis.Redis, cles: Cles, fournisseur_id: str) -> int:
    """Secondes de suspension restantes ; 0 si le fournisseur n'est pas suspendu."""
    return max(0, r.ttl(cles.fournisseur_suspendu(fournisseur_id)))


def noter_echec(r: redis.Redis, cles: Cles, fournisseur_id: str, seuil: int, duree: int) -> tuple[int, bool]:
    """Compte un échec ; au seuil, suspend le fournisseur. Renvoie (échecs, suspension posée à l'instant).

    SET … NX EX : la suspension n'est posée que si elle n'existe pas déjà. Dix appels qui échouent
    ensemble ne la prolongent donc pas dix fois, et elle se lève seule après `duree` secondes.
    """
    cle = cles.fournisseur_echecs(fournisseur_id)
    with r.pipeline() as t:
        incr(t, cle)
        t.expire(cle, FENETRE_ECHECS)
        echecs, _ = t.execute()
    if echecs >= seuil:
        posee = r.set(cles.fournisseur_suspendu(fournisseur_id), f"{echecs} échecs consécutifs", nx=True, ex=duree)
        return echecs, bool(posee)
    return echecs, False


def noter_succes(r: redis.Redis, cles: Cles, fournisseur_id: str) -> None:
    r.delete(cles.fournisseur_echecs(fournisseur_id))


def lever_suspension(r: redis.Redis, cles: Cles, fournisseur_id: str) -> None:
    r.delete(cles.fournisseur_suspendu(fournisseur_id), cles.fournisseur_echecs(fournisseur_id))


def etat(r: redis.Redis, cles: Cles, fournisseurs: list[str]) -> dict[str, dict]:
    """Pour chaque fournisseur : échecs en cours, suspension restante, panne simulée restante."""
    with r.pipeline() as lot:
        for f in fournisseurs:
            lot.get(cles.fournisseur_echecs(f))
            lot.ttl(cles.fournisseur_suspendu(f))
            lot.ttl(cles.panne_simulee(f))
        valeurs = lot.execute()
    return {f: {"echecs": int(valeurs[3 * i] or 0), "suspendu": max(0, valeurs[3 * i + 1]),
                "panne": max(0, valeurs[3 * i + 2])} for i, f in enumerate(fournisseurs)}


# --- commandes de la simulation -----------------------------------------------------------------

def declarer_panne(r: redis.Redis, cles: Cles, fournisseur_id: str, duree: int) -> None:
    """Fait échouer le fournisseur simulé pendant `duree` secondes."""
    r.set(cles.panne_simulee(fournisseur_id), "1", ex=duree)


def en_panne(r: redis.Redis, cles: Cles, fournisseur_id: str) -> bool:
    return bool(r.exists(cles.panne_simulee(fournisseur_id)))


def reparer(r: redis.Redis, cles: Cles, fournisseur_id: str) -> None:
    r.delete(cles.panne_simulee(fournisseur_id))
