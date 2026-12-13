"""Contrôle d'un appel en direct : profil de la clé, quota par fenêtre, budget mensuel."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

import redis

from .cles import Cles
from .commandes import incr

DUREE_BUDGET = 62 * 24 * 3600        # un mois de budget reste lisible un mois après sa fin
DUREE_PROFIL_INCONNU = 30            # une clé inconnue est retenue 30 s : pas de lecture Cassandra à chaque essai


# --- profil associé à une clé d'API (cache du couple cles_api + applications) --------------------

def lire_profil(r: redis.Redis, cles: Cles, empreinte: str) -> dict:
    return r.hgetall(cles.profil(empreinte))


def ecrire_profil(r: redis.Redis, cles: Cles, empreinte: str, profil: dict, modeles_autorises: set[str],
                  duree: int) -> None:
    """Met en cache le profil lu dans Cassandra, avec une durée de vie.

    Le HASH du profil et le SET des modèles autorisés sont écrits dans la même transaction :
    un lecteur ne peut pas voir l'un sans l'autre.
    """
    cle_profil = cles.profil(empreinte)
    with r.pipeline() as t:
        t.delete(cle_profil)
        t.hset(cle_profil, mapping=profil)
        t.expire(cle_profil, duree)
        if profil.get("app_id"):
            cle_modeles = cles.app_modeles(profil["app_id"])
            t.delete(cle_modeles)
            if modeles_autorises:
                t.sadd(cle_modeles, *modeles_autorises)
                t.expire(cle_modeles, duree)
        t.execute()


def retenir_cle_inconnue(r: redis.Redis, cles: Cles, empreinte: str) -> None:
    cle_profil = cles.profil(empreinte)
    with r.pipeline() as t:
        t.hset(cle_profil, "statut", "inconnue")
        t.expire(cle_profil, DUREE_PROFIL_INCONNU)
        t.execute()


def oublier_profil(r: redis.Redis, cles: Cles, empreinte: str) -> int:
    """Invalidation : le prochain appel relira le profil dans Cassandra."""
    return r.delete(cles.profil(empreinte))


def duree_restante_du_profil(r: redis.Redis, cles: Cles, empreinte: str) -> int:
    return r.ttl(cles.profil(empreinte))


def modele_autorise(r: redis.Redis, cles: Cles, app_id: str, modele_id: str) -> bool:
    return bool(r.sismember(cles.app_modeles(app_id), modele_id))


# --- quota d'appels par fenêtre ------------------------------------------------------------------

def compter_appel(r: redis.Redis, cles: Cles, empreinte: str, quota: int, fenetre: int,
                  instant: float | None = None) -> tuple[bool, int, int]:
    """Fenêtre fixe : un compteur par clé d'API et par fenêtre de temps.

    INCR est atomique : mille clients simultanés obtiennent mille valeurs différentes, sans
    lecture préalable. EXPIRE part dans la même transaction, pour qu'un compteur ne reste jamais
    sans durée de vie. Renvoie (autorisé, appels comptés dans la fenêtre, secondes avant la suivante).
    """
    instant = time.time() if instant is None else instant
    cle = cles.quota(empreinte, int(instant // fenetre))
    with r.pipeline() as t:
        incr(t, cle)
        t.expire(cle, 2 * fenetre)
        compte, _ = t.execute()
    return compte <= quota, compte, fenetre - int(instant % fenetre)


def compter_appel_glissant(r: redis.Redis, cles: Cles, empreinte: str, quota: int, fenetre: int,
                           instant: float | None = None) -> tuple[bool, int]:
    """Fenêtre glissante : un ZSET d'instants d'appel par clé d'API (variante étudiée en expérience).

    On retire les instants sortis de la fenêtre, on ajoute l'appel courant, on compte : le quota
    porte alors sur les `fenetre` dernières secondes exactement, et non sur une tranche d'horloge.
    Renvoie (autorisé, appels dans la fenêtre).
    """
    instant = time.time() if instant is None else instant
    cle = cles.quota_glissant(empreinte)
    membre = f"{instant:.6f}:{uuid.uuid4().hex[:8]}"
    with r.pipeline() as t:
        t.zremrangebyscore(cle, "-inf", instant - fenetre)
        t.zadd(cle, {membre: instant})
        t.zcard(cle)
        t.expire(cle, fenetre + 1)
        _, _, compte, _ = t.execute()
    if compte > quota:
        r.zrem(cle, membre)                 # un appel refusé ne consomme pas de place dans la fenêtre
        return False, quota
    return True, compte


def appels_dans_la_fenetre(r: redis.Redis, cles: Cles, empreinte: str, fenetre: int,
                           instant: float | None = None) -> tuple[int, int]:
    """(appels comptés, durée de vie restante du compteur) pour la fenêtre courante."""
    instant = time.time() if instant is None else instant
    cle = cles.quota(empreinte, int(instant // fenetre))
    return int(r.get(cle) or 0), r.ttl(cle)


# --- budget mensuel d'une équipe -----------------------------------------------------------------

@dataclass
class Reservation:
    acceptee: bool
    connu: bool = True          # False : le budget de ce mois n'est pas encore dans Redis
    engage: int = 0             # micro-euros engagés après la tentative
    plafond: int = 0            # micro-euros
    tentatives: int = 0

    @property
    def reste(self) -> int:
        return max(0, self.plafond - self.engage)


def initialiser_budget(r: redis.Redis, cles: Cles, equipe_id: str, mois: str, plafond: int,
                       engage: int | None = None) -> None:
    """Pose le plafond du mois ; `engage` n'est écrasé que s'il est fourni (reconstruction)."""
    cle = cles.budget(equipe_id, mois)
    with r.pipeline() as t:
        t.hset(cle, "plafond", plafond)
        if engage is None:
            t.hsetnx(cle, "engage", 0)
        else:
            t.hset(cle, "engage", engage)
        t.expire(cle, DUREE_BUDGET)
        t.execute()


def lire_budget(r: redis.Redis, cles: Cles, equipe_id: str, mois: str) -> dict[str, int]:
    return {champ: int(valeur) for champ, valeur in r.hgetall(cles.budget(equipe_id, mois)).items()}


def marqueur(appel_id, equipe_id: str, mois: str, montant: int) -> str:
    """Marqueur d'un appel en cours : il porte de quoi retrouver et défaire la réservation."""
    return f"{appel_id}|{equipe_id}|{mois}|{montant}"


def lire_marqueur(texte: str) -> tuple[uuid.UUID, str, str, int]:
    appel_id, equipe_id, mois, montant = texte.split("|")
    return uuid.UUID(appel_id), equipe_id, mois, int(montant)


def reserver(r: redis.Redis, cles: Cles, equipe_id: str, mois: str, montant: int, appel_id,
             instant: float | None = None, tentatives_max: int = 200) -> Reservation:
    """Réserve `montant` micro-euros sur le budget de l'équipe, si le plafond le permet.

    « Lire le montant engagé, vérifier, puis incrémenter » n'est pas atomique : deux appels
    simultanés pourraient lire la même valeur et passer tous les deux. WATCH surveille donc la
    clé du budget ; si elle change entre la lecture et EXEC, EXEC ne fait rien et l'on relit.
    La même transaction inscrit l'appel parmi les appels en cours : une réservation a toujours
    un marqueur, qui permet de la retrouver si la passerelle s'arrête avant de la solder.
    """
    instant = time.time() if instant is None else instant
    cle = cles.budget(equipe_id, mois)
    with r.pipeline() as t:
        for tentative in range(1, tentatives_max + 1):
            try:
                t.watch(cle)
                plafond, engage = t.hmget(cle, "plafond", "engage")      # lecture immédiate
                if plafond is None:
                    t.unwatch()
                    return Reservation(False, connu=False, tentatives=tentative)
                plafond, engage = int(plafond), int(engage or 0)
                if engage + montant > plafond:
                    t.unwatch()                                           # règle métier non satisfaite
                    return Reservation(False, engage=engage, plafond=plafond, tentatives=tentative)
                t.multi()
                t.hincrby(cle, "engage", montant)
                t.zadd(cles.en_cours(), {marqueur(appel_id, equipe_id, mois, montant): instant})
                t.execute()                                               # WatchError si la clé a changé
                return Reservation(True, engage=engage + montant, plafond=plafond, tentatives=tentative)
            except redis.WatchError:
                continue
    raise RuntimeError(f"réservation abandonnée après {tentatives_max} tentatives concurrentes")


def solder(t, cles: Cles, equipe_id: str, mois: str, cout_reel: int, montant_reserve: int, appel_id) -> None:
    """Met en file, dans la transaction `t`, le solde d'une réservation.

    Le montant engagé est corrigé de l'écart entre le coût réel et le montant réservé (négatif
    ou nul). Le marqueur d'appel en cours est retiré dans la même transaction : tant qu'il est
    présent, le solde n'a pas eu lieu ; dès qu'il est absent, le solde a eu lieu une fois.
    """
    cle = cles.budget(equipe_id, mois)
    t.hincrby(cle, "engage", cout_reel - montant_reserve)
    t.hincrby(cle, "appels", 1)
    t.zrem(cles.en_cours(), marqueur(appel_id, equipe_id, mois, montant_reserve))


def liberer(r: redis.Redis, cles: Cles, equipe_id: str, mois: str, montant_reserve: int, appel_id) -> None:
    """Annule une réservation qui n'a donné lieu à aucun appel."""
    with r.pipeline() as t:
        t.hincrby(cles.budget(equipe_id, mois), "engage", -montant_reserve)
        t.zrem(cles.en_cours(), marqueur(appel_id, equipe_id, mois, montant_reserve))
        t.execute()


def appels_en_cours(r: redis.Redis, cles: Cles, plus_vieux_que: float = 0.0,
                    instant: float | None = None) -> list[tuple[str, float]]:
    """Appels réservés mais pas soldés depuis plus de `plus_vieux_que` secondes."""
    instant = time.time() if instant is None else instant
    return r.zrange(cles.en_cours(), "-inf", instant - plus_vieux_que, byscore=True, withscores=True)
