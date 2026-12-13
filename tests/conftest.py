"""Environnement des tests : un keyspace et une base Redis à part, créés puis supprimés.

Les tests n'utilisent ni le keyspace `aiguilleur` ni la base Redis 0 : ils travaillent dans le keyspace
`aiguilleur_test` et dans la base Redis 15, avec le préfixe de clés `test`. Le petit jeu de données y
est généré (graine fixe) et chargé une fois pour toute la session de tests.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aiguilleur.cassandra_db import schema  # noqa: E402
from aiguilleur.config import Config  # noqa: E402
from aiguilleur.connexions import Cles, Contexte, ouvrir_cassandra, ouvrir_redis  # noqa: E402
from aiguilleur.redis_db import entretien  # noqa: E402
from aiguilleur.services import administration, synchronisation  # noqa: E402
from aiguilleur.services.passerelle import Passerelle  # noqa: E402
from aiguilleur.simulation.chargement import charger  # noqa: E402
from aiguilleur.simulation.fournisseurs import FournisseursSimules  # noqa: E402
from aiguilleur.simulation.generateur import Generateur  # noqa: E402


class FournisseursEspions(FournisseursSimules):
    """Fournisseurs simulés qui notent chaque sollicitation : les tests vérifient qui a été appelé."""

    def __init__(self, ctx):
        super().__init__(ctx)
        self.sollicites: list[str] = []

    def appeler(self, m, *args, **kwargs):
        self.sollicites.append(m.fournisseur_id)
        return super().appeler(m, *args, **kwargs)


@pytest.fixture(scope="session")
def ctx(tmp_path_factory) -> Contexte:
    config = Config.depuis_environnement(keyspace="aiguilleur_test", redis_base=15, prefixe="test")
    db = ouvrir_cassandra(config, keyspace=None)
    schema.supprimer(db, config)
    schema.creer(db, config, journal=lambda *_: None)
    contexte = Contexte(config, db, ouvrir_redis(config), Cles(config.prefixe))
    entretien.vider(contexte.r, contexte.cles)
    dossier = tmp_path_factory.mktemp("donnees")
    Generateur("petit", graine=7).generer().ecrire(dossier)
    charger(contexte, dossier, journal_=lambda *_: None)
    synchronisation.initialiser_redis(contexte)
    yield contexte
    entretien.vider(contexte.r, contexte.cles)
    schema.supprimer(db, config)
    contexte.fermer()


@pytest.fixture
def espions(ctx) -> FournisseursEspions:
    return FournisseursEspions(ctx)


@pytest.fixture
def passerelle(ctx, espions) -> Passerelle:
    return Passerelle(ctx, espions)


@pytest.fixture
def cle(ctx):
    """Fabrique de clés neuves : chaque test a ses propres compteurs de quota."""
    delivrees = []

    def delivrer(app_id: str = "assistant-support") -> str:
        nouvelle = administration.delivrer_cle(ctx, app_id, "test")
        delivrees.append(nouvelle)
        return nouvelle

    yield delivrer
    for ancienne in delivrees:
        administration.supprimer_cle(ctx, ancienne)


def raccourcir(ctx: Contexte, **durees) -> Contexte:
    """Le même contexte avec des durées de vie de quelques secondes."""
    return dataclasses.replace(ctx, config=ctx.config.avec(**durees))


@pytest.fixture(scope="session")
def api(ctx) -> str:
    """Partie 2 : l'API HTTP servie par uvicorn dans un fil, sur un port libre. Renvoie son adresse."""
    import socket
    import threading
    import time

    import uvicorn

    from aiguilleur.api.serveur import creer_application

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serveur = uvicorn.Server(uvicorn.Config(creer_application(ctx, connecteurs={}), host="127.0.0.1", port=port,
                                            log_level="warning"))
    fil = threading.Thread(target=serveur.run, daemon=True)
    fil.start()
    for _ in range(200):
        if serveur.started:
            break
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    serveur.should_exit = True
    fil.join(5)
