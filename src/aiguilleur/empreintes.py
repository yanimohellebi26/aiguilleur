"""Empreintes : une clé d'API n'est jamais stockée en clair, une requête se reconnaît à son empreinte."""

from __future__ import annotations

import hashlib
import json


def empreinte_cle(cle: str) -> str:
    """SHA-256 de la clé : c'est elle qui sert d'identifiant dans les deux bases."""
    return hashlib.sha256(cle.encode("utf-8")).hexdigest()


def empreinte_requete(modele_id: str, generation: int, tache: str, temperature: float,
                      sortie_max: int, prompt: str, tokens_contexte: int = 0) -> str:
    """Deux requêtes ont la même empreinte si et seulement si elles sont strictement identiques.

    La génération du modèle entre dans l'empreinte : l'incrémenter rend d'un coup inaccessibles
    toutes les réponses mises en cache pour ce modèle (invalidation sans parcours de clés).
    """
    canonique = json.dumps([modele_id, generation, tache, round(float(temperature), 3), sortie_max,
                            tokens_contexte, prompt],
                           ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonique.encode("utf-8")).hexdigest()


def compter_tokens(texte: str) -> int:
    """Estimation usuelle : environ quatre caractères par token."""
    return max(1, round(len(texte) / 4))
