"""Configuration : tout vient de variables d'environnement (ou d'un fichier .env), rien du code."""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]


def charger_fichier_env(chemin: Path = RACINE / ".env") -> None:
    """Lit un fichier .env (lignes CLE=valeur) sans écraser les variables déjà définies."""
    if not chemin.exists():
        return
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        ligne = ligne.split("#", 1)[0].strip()
        if "=" in ligne:
            nom, valeur = ligne.split("=", 1)
            os.environ.setdefault(nom.strip(), valeur.strip())


def _texte(nom: str, defaut: str) -> str:
    return os.environ.get(nom, "").strip() or defaut


def _entier(nom: str, defaut: int) -> int:
    return int(_texte(nom, str(defaut)))


@dataclass(frozen=True)
class Config:
    # Cassandra
    cassandra_hotes: tuple[str, ...] = ("127.0.0.1",)
    cassandra_port: int = 9042
    keyspace: str = "aiguilleur"
    replication: str = "{'class': 'SimpleStrategy', 'replication_factor': 1}"
    coherence: str = "LOCAL_ONE"          # niveau de cohérence par défaut ; un seul nœud : une réplique suffit
    cassandra_utilisateur: str = ""
    cassandra_mot_de_passe: str = ""
    astra_bundle: str = ""
    astra_jeton: str = ""
    astra_bundle_base64: str = ""         # le bundle lui-même, encodé : pour un hébergeur sans fichiers (secrets)
    # Redis
    redis_hote: str = "127.0.0.1"
    redis_port: int = 6380
    redis_base: int = 0
    redis_mot_de_passe: str = ""
    redis_tls: bool = False
    prefixe: str = "aiguilleur"
    # Durées métier (secondes)
    ttl_profil: int = 300
    ttl_cache: int = 3600
    ttl_session: int = 900
    fenetre_quota: int = 60
    ttl_prompt: int = 7 * 24 * 3600
    ttl_intention: int = 24 * 3600
    seuil_echecs: int = 3
    duree_suspension: int = 30
    # Tailles
    messages_gardes: int = 6
    recents_gardes: int = 50

    @classmethod
    def depuis_environnement(cls, **surcharges) -> "Config":
        charger_fichier_env()
        d = cls()
        config = cls(
            cassandra_hotes=tuple(h.strip() for h in _texte("AIGUILLEUR_CASSANDRA_HOTES", ",".join(d.cassandra_hotes)).split(",")),
            cassandra_port=_entier("AIGUILLEUR_CASSANDRA_PORT", d.cassandra_port),
            keyspace=_texte("AIGUILLEUR_KEYSPACE", d.keyspace),
            replication=_texte("AIGUILLEUR_REPLICATION", d.replication),
            coherence=_texte("AIGUILLEUR_COHERENCE", d.coherence).upper(),
            cassandra_utilisateur=_texte("AIGUILLEUR_CASSANDRA_UTILISATEUR", ""),
            cassandra_mot_de_passe=_texte("AIGUILLEUR_CASSANDRA_MOT_DE_PASSE", ""),
            astra_bundle=_texte("AIGUILLEUR_ASTRA_BUNDLE", ""),
            astra_jeton=_texte("AIGUILLEUR_ASTRA_JETON", ""),
            astra_bundle_base64=_texte("AIGUILLEUR_ASTRA_BUNDLE_BASE64", ""),
            redis_hote=_texte("AIGUILLEUR_REDIS_HOTE", d.redis_hote),
            redis_port=_entier("AIGUILLEUR_REDIS_PORT", d.redis_port),
            redis_base=_entier("AIGUILLEUR_REDIS_BASE", d.redis_base),
            redis_mot_de_passe=_texte("AIGUILLEUR_REDIS_MOT_DE_PASSE", ""),
            redis_tls=_texte("AIGUILLEUR_REDIS_TLS", "non").lower() in ("oui", "1", "true"),
            prefixe=_texte("AIGUILLEUR_REDIS_PREFIXE", d.prefixe),
            ttl_profil=_entier("AIGUILLEUR_TTL_PROFIL", d.ttl_profil),
            ttl_cache=_entier("AIGUILLEUR_TTL_CACHE", d.ttl_cache),
            ttl_session=_entier("AIGUILLEUR_TTL_SESSION", d.ttl_session),
            fenetre_quota=_entier("AIGUILLEUR_FENETRE_QUOTA", d.fenetre_quota),
            ttl_prompt=_entier("AIGUILLEUR_TTL_PROMPT", d.ttl_prompt),
            seuil_echecs=_entier("AIGUILLEUR_SEUIL_ECHECS", d.seuil_echecs),
            duree_suspension=_entier("AIGUILLEUR_DUREE_SUSPENSION", d.duree_suspension),
        )
        return config.avec(**surcharges) if surcharges else config

    def avec(self, **changements) -> "Config":
        """Copie modifiée (les tests et les expériences raccourcissent ainsi les durées)."""
        return dataclasses.replace(self, **changements)
