"""Création, description et suppression du schéma à partir des fichiers cql/*.cql."""

from __future__ import annotations

import re
from pathlib import Path

from cassandra import InvalidRequest

from ..config import RACINE, Config
from ..connexions import Cassandra

DOSSIER = RACINE / "cql"


def _sans_commentaire(ligne: str) -> str:
    """Retire un commentaire « -- … » situé hors d'une chaîne entre apostrophes."""
    dans_chaine = False
    for i, caractere in enumerate(ligne):
        if caractere == "'":
            dans_chaine = not dans_chaine
        elif caractere == "-" and ligne[i:i + 2] == "--" and not dans_chaine:
            return ligne[:i]
    return ligne


def instructions(fichier: Path) -> list[str]:
    """Les instructions CQL d'un fichier, sans commentaires, une par élément."""
    texte = "\n".join(_sans_commentaire(l) for l in fichier.read_text(encoding="utf-8").splitlines())
    return [" ".join(i.split()) for i in texte.split(";") if i.strip()]


def creer(db: Cassandra, config: Config, journal=print) -> None:
    """Exécute dans l'ordre les fichiers 01 à 06. Peut être relancé sans dégât (IF NOT EXISTS)."""
    astra = bool(config.astra_bundle or config.astra_bundle_base64)
    for fichier in sorted(DOSSIER.glob("0*.cql")):
        if fichier.name.startswith("01") and astra:
            # Astra DB refuse CREATE KEYSPACE en CQL : le keyspace se crée dans sa console.
            journal(f"  {fichier.name:<18} Astra DB : keyspace {config.keyspace} créé dans la console, pas en CQL")
            db.session.set_keyspace(config.keyspace)
            continue
        for cql in instructions(fichier):
            if fichier.name.startswith("01"):
                # Le nom du keyspace et sa réplication viennent de la configuration.
                cql = re.sub(r"(KEYSPACE IF NOT EXISTS) \w+", rf"\1 {config.keyspace}", cql)
                cql = re.sub(r"replication = \{[^}]*\}", f"replication = {config.replication}", cql)
            try:
                db.executer_brut(cql)
                journal(f"  {fichier.name:<18} {cql[:78]}{'…' if len(cql) > 78 else ''}")
            except InvalidRequest as erreur:
                if "already exists" not in str(erreur) and "conflicts with an existing" not in str(erreur):
                    raise
                journal(f"  {fichier.name:<18} déjà appliqué : {cql[:60]}…")
            if fichier.name.startswith("01"):
                db.session.set_keyspace(config.keyspace)


def supprimer(db: Cassandra, config: Config) -> None:
    db.executer_brut(f"DROP KEYSPACE IF EXISTS {config.keyspace}")


def decrire(db: Cassandra, config: Config) -> list[dict]:
    """Tables du keyspace avec leur clé primaire, lues dans les métadonnées du cluster."""
    db.cluster.refresh_schema_metadata()
    keyspace = db.cluster.metadata.keyspaces[config.keyspace]
    tables = []
    for nom, table in sorted(keyspace.tables.items()):
        tables.append({
            "table": nom,
            "partition": ", ".join(c.name for c in table.partition_key),
            "clustering": ", ".join(
                f"{c.name} {'DESC' if c.is_reversed else 'ASC'}" for c in table.clustering_key) or "—",
            "colonnes": len(table.columns),
            "index": ", ".join(table.indexes) or "—",
        })
    return tables


def replication(db: Cassandra, config: Config) -> str:
    ligne = db.executer_brut(
        f"SELECT replication FROM system_schema.keyspaces WHERE keyspace_name = '{config.keyspace}'").one()
    if ligne is None:
        return "keyspace absent"
    reglages = dict(ligne.replication)
    strategie = reglages.pop("class").rsplit(".", 1)[-1]
    return strategie + " · " + ", ".join(f"{nom} = {valeur}" for nom, valeur in sorted(reglages.items()))
