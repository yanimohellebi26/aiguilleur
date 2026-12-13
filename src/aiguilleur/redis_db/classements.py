"""Compteurs en direct, classements et flux des derniers appels.

    classements  ZSET  …:classement:<nom>:<jour>     ZINCRBY à chaque appel ; un ZSET par jour
    compteurs    HASH  …:stats:heure:<AAAAMMJJHH>    HINCRBY ; un HASH par heure et un par jour
                 HASH  …:stats:jour:<AAAA-MM-JJ>
    flux         LIST  …:recents:appels              derniers appels toutes applications confondues
"""

from __future__ import annotations

import json

import redis

from .cles import Cles
from .commandes import zrange_decroissant

DUREE_CLASSEMENT = 40 * 24 * 3600
DUREE_STATS_HEURE = 2 * 24 * 3600

MODELES_APPELS = "modeles:appels"       # nombre d'appels par modèle
MODELES_COUT = "modeles:cout"           # dépense par modèle, en micro-euros
MODELES_LATENCE = "modeles:latence"     # somme des durées par modèle, en millisecondes
APPS_COUT = "apps:cout"                 # dépense par application, en micro-euros


def noter_appel(t, cles: Cles, jour: str, modele_id: str, app_id: str, cout_micros: int,
                latence_ms: int) -> None:
    """Met en file, dans la transaction `t`, la mise à jour des quatre classements du jour."""
    for nom, membre, increment in ((MODELES_APPELS, modele_id, 1), (MODELES_COUT, modele_id, cout_micros),
                                   (MODELES_LATENCE, modele_id, latence_ms), (APPS_COUT, app_id, cout_micros)):
        cle = cles.classement(nom, jour)
        t.zincrby(cle, increment, membre)
        t.expire(cle, DUREE_CLASSEMENT)


def palmares(r: redis.Redis, cles: Cles, nom: str, jours: list[str], n: int = 10) -> list[tuple[str, float]]:
    """Les n premiers d'un classement, sur un jour ou sur plusieurs.

    Sur plusieurs jours, ZUNIONSTORE additionne les scores des classements quotidiens dans une clé
    temporaire, lue puis supprimée dans la même transaction.
    """
    if len(jours) == 1:
        return zrange_decroissant(r, cles.classement(nom, jours[0]), 0, n - 1)
    temporaire = cles.tmp("palmares")
    with r.pipeline() as t:
        t.zunionstore(temporaire, [cles.classement(nom, j) for j in jours], aggregate="SUM")
        zrange_decroissant(t, temporaire, 0, n - 1)
        t.unlink(temporaire)
        _, classement, _ = t.execute()
    return classement


def rang(r: redis.Redis, cles: Cles, nom: str, jour: str, membre: str) -> tuple[int | None, float | None]:
    """Place (1 = premier) et score d'un membre dans un classement du jour."""
    cle = cles.classement(nom, jour)
    place = r.zrevrank(cle, membre)
    return (None if place is None else place + 1), r.zscore(cle, membre)


def latences_moyennes(r: redis.Redis, cles: Cles, jour: str) -> list[tuple[str, float]]:
    """Durée moyenne par modèle : somme des durées divisée par le nombre d'appels, du plus lent au plus rapide.

    Une moyenne ne s'incrémente pas ; on tient donc deux compteurs additifs et l'on divise à la lecture.
    """
    appels = dict(r.zrange(cles.classement(MODELES_APPELS, jour), 0, -1, withscores=True))
    sommes = dict(r.zrange(cles.classement(MODELES_LATENCE, jour), 0, -1, withscores=True))
    moyennes = [(m, sommes.get(m, 0.0) / n) for m, n in appels.items() if n]
    return sorted(moyennes, key=lambda x: -x[1])


def compter(t, cles: Cles, heure: str, jour: str, champs: dict[str, int]) -> None:
    """Met en file l'incrément de compteurs de l'heure et du jour (plusieurs champs d'un même HASH)."""
    for cle, duree in ((cles.stats_heure(heure), DUREE_STATS_HEURE), (cles.stats_jour(jour), DUREE_CLASSEMENT)):
        for champ, increment in champs.items():
            t.hincrby(cle, champ, increment)
        t.expire(cle, duree)


def compter_maintenant(r: redis.Redis, cles: Cles, heure: str, jour: str, champs: dict[str, int]) -> None:
    with r.pipeline() as t:
        compter(t, cles, heure, jour, champs)
        t.execute()


def stats_heure(r: redis.Redis, cles: Cles, heure: str) -> dict[str, int]:
    return {c: int(v) for c, v in r.hgetall(cles.stats_heure(heure)).items()}


def stats_jour(r: redis.Redis, cles: Cles, jour: str) -> dict[str, int]:
    return {c: int(v) for c, v in r.hgetall(cles.stats_jour(jour)).items()}


def pousser_recent(t, cles: Cles, resume: dict, garder: int) -> None:
    """Met en file l'ajout d'un appel en tête du flux, puis la coupe au-delà de `garder` éléments."""
    t.lpush(cles.recents(), json.dumps(resume, ensure_ascii=False))
    t.ltrim(cles.recents(), 0, garder - 1)


def recents(r: redis.Redis, cles: Cles, n: int = 20) -> list[dict]:
    return [json.loads(x) for x in r.lrange(cles.recents(), 0, n - 1)]
