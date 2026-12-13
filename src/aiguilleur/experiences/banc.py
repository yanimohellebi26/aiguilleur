"""Banc d'essai : un environnement à part pour les expériences.

Les expériences ne touchent ni au keyspace `aiguilleur` ni à la base Redis 0. Elles travaillent dans un
keyspace créé pour l'occasion et dans la base Redis 14 (préfixe de clés `exp`), où un jeu de données
généré avec une graine fixe est chargé. Tout est supprimé à la fermeture du banc.
"""

from __future__ import annotations

import tempfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from ..cassandra_db import comptes, schema
from ..config import Config
from ..connexions import Contexte, ouvrir_cassandra, ouvrir_redis
from ..domaine import maintenant
from ..redis_db import entretien
from ..redis_db.cles import Cles
from ..services import administration, synchronisation
from ..simulation.chargement import charger
from ..simulation.generateur import Generateur

BASE_REDIS = 14
PREFIXE = "exp"


def _silence(*_args, **_kwargs) -> None:
    pass


def ouvrir_banc(taille: str = "petit", graine: int = 7, keyspace: str | None = None, redis: bool = True,
                base_redis: int = BASE_REDIS, prefixe: str = PREFIXE) -> Contexte:
    """Crée le keyspace du banc, y charge un jeu de données, initialise Redis. Renvoie le contexte.

    Les essais de charge (partie 2) ont leur propre banc : base Redis 13, préfixe `charge`.
    """
    config = Config.depuis_environnement(keyspace=keyspace or f"aiguilleur_exp_{taille}", redis_base=base_redis,
                                         prefixe=prefixe)
    db = ouvrir_cassandra(config, keyspace=None)
    schema.supprimer(db, config)
    schema.creer(db, config, journal=_silence)
    ctx = Contexte(config, db, ouvrir_redis(config), Cles(config.prefixe))
    if redis:
        entretien.vider(ctx.r, ctx.cles)
    with tempfile.TemporaryDirectory(prefix="aiguilleur_banc_") as dossier:
        Generateur(taille, graine=graine).generer().ecrire(Path(dossier))
        ctx.bilan_du_chargement = charger(ctx, Path(dossier), journal_=_silence)
    if redis:
        synchronisation.initialiser_redis(ctx)
    return ctx


def fermer_banc(ctx: Contexte, redis: bool = True) -> None:
    if redis:
        entretien.vider(ctx.r, ctx.cles)
    schema.supprimer(ctx.db, ctx.config)
    ctx.fermer()


@contextmanager
def banc(taille: str = "petit", graine: int = 7, keyspace: str | None = None, redis: bool = True):
    ctx = ouvrir_banc(taille, graine, keyspace, redis)
    try:
        yield ctx
    finally:
        fermer_banc(ctx, redis)


def application_d_essai(ctx: Contexte, app_id: str = "banc-app", equipe_id: str = "banc",
                        budget: str = "1000.00", quota: int = 1_000_000,
                        modeles: tuple[str, ...] = ("aquilon-moyen", "ceres-flash"), cache: str = "oui",
                        tache: str = "dialogue") -> str:
    """Une équipe au budget large et une application au quota large : les mesures ne butent pas sur un refus.

    Renvoie une clé d'API neuve pour cette application.
    """
    if comptes.lire_equipe(ctx.db, equipe_id) is None:
        comptes.enregistrer_equipe(ctx.db, equipe_id, "Banc d'essai", "—", Decimal(budget), maintenant())
    if comptes.lire_application(ctx.db, app_id) is None:
        administration.creer_application(ctx, app_id, equipe_id, "Application du banc d'essai", "lot", quota,
                                         set(modeles), {"cache": cache, "tache": tache}, {"essai"})
    return administration.delivrer_cle(ctx, app_id, "banc")
