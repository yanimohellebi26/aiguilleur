"""Grappe Cassandra de trois nœuds, dans des conteneurs jetables.

Les trois nœuds forment un seul datacenter (« datacenter1 », un rack). Chacun reçoit 16 tokens
(vnodes), comme le Cassandra local du projet. Le tas Java est limité à 400 Mo par nœud : la grappe sert à
observer des comportements, pas à mesurer des performances.

Les trois nœuds figurent dans la liste des nœuds de contact les uns des autres : un nœud peut ainsi
redémarrer alors que les deux autres sont arrêtés, ce dont l'étude a besoin.
"""

from __future__ import annotations

import logging
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from cassandra import ConsistencyLevel, Unavailable
from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile, NoHostAvailable
from cassandra.policies import FallthroughRetryPolicy, WhiteListRoundRobinPolicy
from cassandra.query import SimpleStatement

from ..cassandra_db import schema
from ..config import Config
from ..connexions import Cassandra, Contexte, ouvrir_cassandra, ouvrir_redis
from ..redis_db import entretien
from ..redis_db.cles import Cles
from ..simulation.chargement import charger
from ..simulation.generateur import Generateur
from . import conteneurs as C

NOEUDS = {"cassandra-1": C.adresse(11), "cassandra-2": C.adresse(12), "cassandra-3": C.adresse(13)}
LETTRES = {"cassandra-1": "A", "cassandra-2": "B", "cassandra-3": "C"}
KEYSPACE = "aiguilleur_etude"
REPLICATION = "{'class': 'NetworkTopologyStrategy', 'datacenter1': 3}"
BASE_REDIS, PREFIXE = 13, "etude"          # la partie Redis d'un appel passe par le Redis du projet, dans une base à part

logging.getLogger("cassandra").setLevel(logging.CRITICAL)      # le pilote signale chaque nœud arrêté : attendu ici


def lettre(ip: str) -> str:
    return next(LETTRES[nom] for nom, adresse in NOEUDS.items() if adresse == ip)


def _lancer_noeud(nom: str) -> None:
    C.lancer(nom, C.IMAGE_CASSANDRA, NOEUDS[nom], environnement={
        "CASSANDRA_CLUSTER_NAME": "aiguilleur-etude",
        "CASSANDRA_SEEDS": ",".join(NOEUDS.values()),
        "CASSANDRA_NUM_TOKENS": "16",
        "MAX_HEAP_SIZE": "400M",
        "HEAP_NEWSIZE": "100M",
    })


def repond(nom: str) -> bool:
    """Le nœud accepte-t-il une requête CQL ?"""
    if not C.port_ouvert(NOEUDS[nom], 9042):
        return False
    session = ouvrir_sur(nom, delai=3)
    try:
        session.session.execute("SELECT release_version FROM system.local")
        return True
    finally:
        session.fermer()


def ouvrir_sur(nom: str, keyspace: str | None = None, delai: float = 12, coherence: str = "ONE") -> Cassandra:
    """Session dont toutes les requêtes passent par ce nœud : il en est le coordinateur."""
    ip = NOEUDS[nom]
    profil = ExecutionProfile(load_balancing_policy=WhiteListRoundRobinPolicy([ip]),
                              retry_policy=FallthroughRetryPolicy(),     # un refus est rendu tel quel, sans nouvel essai
                              consistency_level=ConsistencyLevel.name_to_value[coherence], request_timeout=delai)
    cluster = Cluster([ip], execution_profiles={EXEC_PROFILE_DEFAULT: profil}, connect_timeout=5,
                      control_connection_timeout=5)
    session = cluster.connect()
    if keyspace:
        session.set_keyspace(keyspace)
    return Cassandra(cluster, session, keyspace or "")


def refus_du_coordinateur(erreur: Exception) -> Unavailable | None:
    """Le refus « répliques insuffisantes » contenu dans une erreur du pilote, s'il y en a un.

    Après un tel refus, le pilote essaie par défaut un autre coordinateur ; s'il n'en reste aucun, il
    rend « aucun nœud disponible » et y joint le refus d'origine.
    """
    if isinstance(erreur, Unavailable):
        return erreur
    if isinstance(erreur, NoHostAvailable) and isinstance(erreur.errors, dict):
        return next((e for e in erreur.errors.values() if isinstance(e, Unavailable)), None)
    return None


def preparer_la_sonde() -> None:
    """Keyspace de l'étude (trois répliques) et table d'une ligne servant à sonder l'état de la grappe."""
    db = ouvrir_sur("cassandra-1", delai=60)
    try:
        db.executer_brut(f"CREATE KEYSPACE IF NOT EXISTS {KEYSPACE} WITH replication = {REPLICATION}")
        db.executer_brut(f"CREATE TABLE IF NOT EXISTS {KEYSPACE}.sonde (id int PRIMARY KEY, valeur text)")
        db.session.execute(SimpleStatement(f"INSERT INTO {KEYSPACE}.sonde (id, valeur) VALUES (1, 'présent')",
                                           consistency_level=ConsistencyLevel.ALL))
    finally:
        db.fermer()


def repliques_vues_par(nom: str) -> int | None:
    """Combien de nœuds ce coordinateur croit-il en service ?

    Une lecture au niveau ALL sur un keyspace à trois répliques le dit sans autre outil : elle est
    acceptée si les trois répondent ; sinon le coordinateur la refuse en donnant le nombre de répliques
    qu'il sait en vie. `None` : il attend encore un nœud qui ne répond plus (délai dépassé).
    """
    db = ouvrir_sur(nom, delai=8)
    try:
        db.session.execute(SimpleStatement(f"SELECT valeur FROM {KEYSPACE}.sonde WHERE id = 1",
                                           consistency_level=ConsistencyLevel.ALL))
        return 3
    except Unavailable as refus:
        return refus.alive_replicas
    except Exception:
        return None
    finally:
        db.fermer()


def demarrer(journal=print) -> dict[str, float]:
    """Démarre les trois nœuds l'un après l'autre (ceux qui tournent déjà sont gardés). Renvoie les durées."""
    durees = {}
    for nom in NOEUDS:
        debut = time.monotonic()
        if not C.en_marche(nom):
            if C.nom_complet(nom) in C.existants():
                C.demarrer(nom)
            else:
                _lancer_noeud(nom)
        C.attendre(lambda: repond(nom), 300, pas=2, quoi=f"démarrage de {nom}")
        durees[nom] = time.monotonic() - debut
        journal(f"nœud {LETTRES[nom]} ({NOEUDS[nom]}) prêt en {durees[nom]:.0f} s")
    preparer_la_sonde()
    attendre_en_service("ABC")
    return durees


def nom_de(lettre_: str) -> str:
    return next(nom for nom, l in LETTRES.items() if l == lettre_)


def attendre_en_service(lettres: str, delai: float = 180) -> float:
    """Attend que chaque nœud en service (« AB », « C »…) sache exactement lesquels le sont. Renvoie le temps attendu."""
    def accord() -> bool:
        return all(repliques_vues_par(nom_de(l)) == len(lettres) for l in lettres)

    return C.attendre(accord, delai, pas=1, quoi=f"grappe réduite à {lettres}")


def arreter(lettres: str, restent: str) -> float:
    """Arrête proprement les nœuds donnés ; attend que ceux qui restent l'aient constaté."""
    debut = time.monotonic()
    for l in lettres:
        C.arreter(nom_de(l), delai=60)
    if restent:
        attendre_en_service(restent)
    return time.monotonic() - debut


def redemarrer(lettres: str, en_service_ensuite: str) -> float:
    """Redémarre les nœuds donnés ; attend que la grappe soit dans l'état annoncé."""
    debut = time.monotonic()
    for l in lettres:
        C.demarrer(nom_de(l))
    for l in lettres:
        C.attendre(lambda: repond(nom_de(l)), 300, pas=2, quoi=f"redémarrage du nœud {l}")
    attendre_en_service(en_service_ensuite)
    return time.monotonic() - debut


def config(coherence: str = "QUORUM", **surcharges) -> Config:
    return Config.depuis_environnement(cassandra_hotes=tuple(NOEUDS.values()), cassandra_port=9042, keyspace=KEYSPACE,
                                       replication=REPLICATION, coherence=coherence, redis_base=BASE_REDIS,
                                       prefixe=PREFIXE, **surcharges)


def ouvrir(keyspace: str | None = KEYSPACE, coherence: str = "QUORUM") -> Cassandra:
    """Session ordinaire sur la grappe : le pilote choisit le coordinateur parmi les nœuds en service."""
    return ouvrir_cassandra(config(coherence), keyspace=keyspace)


def contexte(coherence: str = "QUORUM", **surcharges) -> Contexte:
    """Le contexte habituel du projet, branché sur la grappe : le code métier s'exécute sans modification."""
    cfg = config(coherence, **surcharges)
    return Contexte(cfg, ouvrir_cassandra(cfg, keyspace=KEYSPACE), ouvrir_redis(cfg), Cles(cfg.prefixe))


def charger_le_jeu(journal=print) -> dict | None:
    """Crée le schéma du projet dans le keyspace de l'étude et y charge le petit jeu de données, s'il n'y est pas."""
    cfg = config()
    db = ouvrir_cassandra(cfg, keyspace=None)
    try:
        db.cluster.refresh_schema_metadata()
        if "applications" in db.cluster.metadata.keyspaces[KEYSPACE].tables:
            return None
        debut = time.monotonic()
        schema.creer(db, cfg, journal=lambda *_: None)
        ctx = Contexte(cfg, db, ouvrir_redis(cfg), Cles(cfg.prefixe))
        with tempfile.TemporaryDirectory(prefix="aiguilleur_etude_") as dossier:
            Generateur("petit", graine=7).generer().ecrire(Path(dossier))
            bilan = charger(ctx, Path(dossier), journal_=lambda *_: None)
        ctx.r.close()
        journal(f"schéma du projet créé et petit jeu chargé au niveau QUORUM : {bilan['appels_par_id']} appels, "
                f"{time.monotonic() - debut:.0f} s")
        return bilan
    finally:
        db.fermer()


def vider_redis() -> None:
    cfg = config()
    r = ouvrir_redis(cfg)
    entretien.vider(r, Cles(cfg.prefixe))
    r.close()


def supprimer() -> None:
    C.supprimer(*NOEUDS)


@contextmanager
def grappe(journal=print, garder: bool = False):
    demarrer(journal)
    try:
        yield
    finally:
        if not garder:
            supprimer()
