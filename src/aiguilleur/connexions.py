"""Ouverture des deux connexions, dans le style du TP SmartShop : une `session` Cassandra, un client `r` Redis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

import redis
from cassandra import ConsistencyLevel
from cassandra.auth import PlainTextAuthProvider
from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile, ResultSet, Session
from cassandra.concurrent import execute_concurrent_with_args
from cassandra.policies import DCAwareRoundRobinPolicy, TokenAwarePolicy
from cassandra.query import UNSET_VALUE

from .config import Config
from .redis_db.cles import Cles


class Cassandra:
    """Enveloppe mince autour de la session du pilote.

    Chaque requête CQL est préparée une fois puis réutilisée : le serveur ne l'analyse qu'à la
    première exécution, et le pilote sait vers quel nœud l'envoyer d'après la clé de partition.
    """

    def __init__(self, cluster: Cluster, session: Session, keyspace: str):
        self.cluster = cluster
        self.session = session
        self.keyspace = keyspace
        self.nb_requetes = 0
        self.observees: list[tuple[str, list]] | None = None     # si c'est une liste, chaque requête y est notée
        self._preparees: dict[str, object] = {}

    def preparer(self, cql: str):
        if cql not in self._preparees:
            self._preparees[cql] = self.session.prepare(cql)
        return self._preparees[cql]

    def executer(self, cql: str, parametres: Sequence = (), coherence: int | None = None,
                 ecrire_les_absents: bool = False) -> ResultSet:
        """Exécute une requête préparée.

        Une valeur `None` n'est pas envoyée (sauf demande contraire) : écrire explicitement un
        null dans Cassandra crée un marqueur de suppression (tombstone) inutile.
        """
        if self.observees is not None:
            self.observees.append((" ".join(cql.split()), list(parametres)))
        if not ecrire_les_absents:
            parametres = [UNSET_VALUE if p is None else p for p in parametres]
        lie = self.preparer(cql).bind(parametres)
        if coherence is not None:
            lie.consistency_level = coherence
        self.nb_requetes += 1
        return self.session.execute(lie)

    def executer_brut(self, cql: str) -> ResultSet:
        """Pour les instructions de définition du schéma, qui ne se préparent pas."""
        self.nb_requetes += 1
        if self.observees is not None:
            self.observees.append((" ".join(cql.split()), []))
        return self.session.execute(cql)

    def executer_en_nombre(self, cql: str, lots: Iterable[Sequence], simultanes: int = 64) -> int:
        """Chargement en masse : la même requête préparée, exécutée pour beaucoup de lignes."""
        lots = [[UNSET_VALUE if p is None else p for p in lot] for lot in lots]
        if lots:
            execute_concurrent_with_args(self.session, self.preparer(cql), lots, concurrency=simultanes)
            self.nb_requetes += len(lots)
        return len(lots)

    def fermer(self) -> None:
        self.cluster.shutdown()


def chemin_du_bundle(config: Config) -> str:
    """Le Secure Connect Bundle d'Astra : un chemin, ou son contenu en base64 écrit dans un fichier temporaire
    lisible du seul utilisateur. Il ne passe jamais par le dépôt."""
    if config.astra_bundle or not config.astra_bundle_base64:
        return config.astra_bundle
    import base64
    import os
    import tempfile
    dossier = tempfile.mkdtemp(prefix="aiguilleur_astra_")
    chemin = os.path.join(dossier, "bundle.zip")
    with open(os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(base64.b64decode(config.astra_bundle_base64))
    return chemin


def ouvrir_cassandra(config: Config, keyspace: str | None = "") -> Cassandra:
    """Connexion à Cassandra. `keyspace=None` : sans keyspace (avant sa création)."""
    profil = ExecutionProfile(
        load_balancing_policy=TokenAwarePolicy(DCAwareRoundRobinPolicy()),
        consistency_level=ConsistencyLevel.name_to_value[config.coherence],   # réglable : AIGUILLEUR_COHERENCE
        request_timeout=30,
    )
    options = {"execution_profiles": {EXEC_PROFILE_DEFAULT: profil}}
    if config.astra_bundle or config.astra_bundle_base64:   # Astra DB : bundle et jeton fournis par l'environnement
        options["cloud"] = {"secure_connect_bundle": chemin_du_bundle(config)}
        options["auth_provider"] = PlainTextAuthProvider("token", config.astra_jeton)
        cluster = Cluster(**options)
    else:                                         # Cassandra local ou conteneur
        if config.cassandra_utilisateur:
            options["auth_provider"] = PlainTextAuthProvider(config.cassandra_utilisateur,
                                                             config.cassandra_mot_de_passe)
        cluster = Cluster(list(config.cassandra_hotes), port=config.cassandra_port, **options)
    session = cluster.connect()
    if keyspace is not None:
        session.set_keyspace(keyspace or config.keyspace)
    return Cassandra(cluster, session, keyspace or config.keyspace)


def ouvrir_redis(config: Config) -> redis.Redis:
    """Connexion à Redis ; `decode_responses=True` pour manipuler du texte et non des octets."""
    return redis.Redis(
        host=config.redis_hote, port=config.redis_port, db=config.redis_base,
        password=config.redis_mot_de_passe or None, ssl=config.redis_tls,
        decode_responses=True, socket_connect_timeout=10,
    )


@dataclass
class Contexte:
    """Ce dont toutes les fonctions métier ont besoin : la configuration et les deux connexions."""
    config: Config
    db: Cassandra
    r: redis.Redis
    cles: Cles

    def fermer(self) -> None:
        self.db.fermer()
        self.r.close()


def ouvrir(config: Config | None = None, keyspace: str | None = "") -> Contexte:
    config = config or Config.depuis_environnement()
    return Contexte(config, ouvrir_cassandra(config, keyspace), ouvrir_redis(config), Cles(config.prefixe))
