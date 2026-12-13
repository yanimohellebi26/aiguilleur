"""Traces d'agents dans Redis : ce qui est en cours, et le palmarès des outils du jour.

    ouverts     HASH  …:trace:<session>:ouverts         span_id -> résumé JSON ; HDEL quand le span se termine
    outils      ZSET  …:classement:outils:<jour>        appels par outil
                ZSET  …:classement:outils_ms:<jour>     durée cumulée par outil (ms)
                ZSET  …:classement:outils_erreurs:<jour>  échecs par outil

Cassandra garde la trace complète ; Redis ne sert qu'à voir une exécution en cours et à compter.
"""

from __future__ import annotations

import json

import redis

from .classements import DUREE_CLASSEMENT
from .cles import Cles


def ouvrir_span(r: redis.Redis, cles: Cles, session_id, span_id, resume: dict, duree: int) -> None:
    cle = cles.trace_ouverts(session_id)
    with r.pipeline() as t:
        t.hset(cle, str(span_id), json.dumps(resume, ensure_ascii=False))
        t.expire(cle, duree)
        t.execute()


def clore_span(r: redis.Redis, cles: Cles, session_id, span_id, type_: str, nom: str, duree_ms: int,
               statut: str, jour: str) -> None:
    """Retire le span des spans ouverts et, pour un outil, met à jour les palmarès du jour (une transaction)."""
    with r.pipeline() as t:
        t.hdel(cles.trace_ouverts(session_id), str(span_id))
        if type_ == "outil":
            for nom_classement, increment in (("outils", 1), ("outils_ms", duree_ms),
                                              ("outils_erreurs", 1 if statut == "erreur" else 0)):
                cle = cles.classement(nom_classement, jour)
                t.zincrby(cle, increment, nom)
                t.expire(cle, DUREE_CLASSEMENT)
        t.execute()


def ouverts(r: redis.Redis, cles: Cles, session_id) -> dict[str, dict]:
    return {span_id: json.loads(resume) for span_id, resume in r.hgetall(cles.trace_ouverts(session_id)).items()}


def outils_du_jour(r: redis.Redis, cles: Cles, jour: str) -> list[dict]:
    """Par outil : nombre d'appels, durée moyenne, échecs ; les plus appelés d'abord."""
    with r.pipeline() as t:
        t.zrevrange(cles.classement("outils", jour), 0, -1, withscores=True)
        t.zrange(cles.classement("outils_ms", jour), 0, -1, withscores=True)
        t.zrange(cles.classement("outils_erreurs", jour), 0, -1, withscores=True)
        appels, durees, erreurs = t.execute()
    durees, erreurs = dict(durees), dict(erreurs)
    return [{"outil": nom, "appels": int(n), "duree_moyenne_ms": durees.get(nom, 0) / n if n else 0.0,
             "erreurs": int(erreurs.get(nom, 0))} for nom, n in appels]
