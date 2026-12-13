"""Sessions d'agents : état courant, derniers échanges, liste des sessions actives.

    état        HASH  …:session:<id>            compteurs modifiés champ par champ ; expire après inactivité
    échanges    LIST  …:session:<id>:messages   les derniers échanges seulement (LPUSH + LTRIM)
    actives     ZSET  …:sessions:actives        membre = session, score = instant de dernière activité

Le HASH expire tout seul (durée de vie repoussée à chaque étape). Un membre de ZSET, lui, ne peut
pas expirer : les sessions trop anciennes sont retirées par plage de score à chaque consultation.
"""

from __future__ import annotations

import time

import redis

from .cles import Cles
from .commandes import zrange_decroissant


def ouvrir(r: redis.Redis, cles: Cles, session_id, app_id: str, equipe_id: str, objet: str | None,
           duree: int, instant: float | None = None) -> None:
    instant = time.time() if instant is None else instant
    cle = cles.session(session_id)
    with r.pipeline() as t:
        t.hset(cle, mapping={"app_id": app_id, "equipe_id": equipe_id, "objet": objet or "", "etapes": 0,
                             "tokens": 0, "cout_micros": 0, "debut": instant, "derniere_activite": instant})
        t.expire(cle, duree)
        t.zadd(cles.sessions_actives(), {str(session_id): instant})
        t.execute()


def lire(r: redis.Redis, cles: Cles, session_id) -> dict:
    """L'état de la session ; dictionnaire vide si elle est close (expirée ou fermée)."""
    return r.hgetall(cles.session(session_id))


def prendre_numero_d_etape(r: redis.Redis, cles: Cles, session_id) -> int:
    """Attribue le numéro de l'étape suivante. HINCRBY est atomique : jamais deux fois le même numéro."""
    return r.hincrby(cles.session(session_id), "etapes", 1)


def noter_etape(t, cles: Cles, session_id, tokens: int, cout_micros: int, echange: str, duree: int,
                garder: int, instant: float) -> None:
    """Met en file, dans la transaction `t`, la mise à jour d'une session après une étape."""
    cle, cle_messages = cles.session(session_id), cles.session_messages(session_id)
    t.hincrby(cle, "tokens", tokens)
    t.hincrby(cle, "cout_micros", cout_micros)
    t.hset(cle, "derniere_activite", instant)
    t.expire(cle, duree)                       # expiration glissante : chaque étape repousse l'échéance
    t.lpush(cle_messages, echange)             # le plus récent en tête
    t.ltrim(cle_messages, 0, garder - 1)       # on ne garde que les derniers échanges
    t.expire(cle_messages, duree)
    t.zadd(cles.sessions_actives(), {str(session_id): instant})


def echanges(r: redis.Redis, cles: Cles, session_id) -> list[str]:
    return r.lrange(cles.session_messages(session_id), 0, -1)


def duree_restante(r: redis.Redis, cles: Cles, session_id) -> int:
    return r.ttl(cles.session(session_id))


def actives(r: redis.Redis, cles: Cles, duree: int, instant: float | None = None) -> list[tuple[str, float]]:
    """Sessions actives, de la plus récemment active à la plus ancienne."""
    instant = time.time() if instant is None else instant
    with r.pipeline() as t:
        t.zremrangebyscore(cles.sessions_actives(), "-inf", f"({instant - duree}")   # ménage des sessions closes
        zrange_decroissant(t, cles.sessions_actives(), 0, -1)
        _, liste = t.execute()
    return liste


def fermer(r: redis.Redis, cles: Cles, session_id) -> int:
    """Fermeture explicite : suppression immédiate, à distinguer de l'expiration."""
    with r.pipeline() as t:
        t.delete(cles.session(session_id), cles.session_messages(session_id))
        t.zrem(cles.sessions_actives(), str(session_id))
        supprimees, _ = t.execute()
    return supprimees
