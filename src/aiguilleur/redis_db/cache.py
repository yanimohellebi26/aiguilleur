"""Cache de réponses : une requête strictement identique est resservie sans solliciter le fournisseur.

    réponse      STRING  …:cache:rep:<empreinte de la requête>   JSON, avec durée de vie (SET … EX)
    génération   STRING  …:cache:gen:<modèle>                    compteur (INCR)

L'empreinte d'une requête contient la génération du modèle. Invalider toutes les réponses d'un
modèle revient à incrémenter ce compteur : les anciennes clés ne sont plus jamais demandées et
disparaissent d'elles-mêmes à l'expiration. Aucun parcours de clés n'est nécessaire.
"""

from __future__ import annotations

import json

import redis

from .cles import Cles
from .commandes import incr


def generation(r: redis.Redis, cles: Cles, modele_id: str) -> int:
    return int(r.get(cles.cache_generation(modele_id)) or 0)


def lire(r: redis.Redis, cles: Cles, empreinte: str) -> dict | None:
    valeur = r.get(cles.cache_reponse(empreinte))
    return json.loads(valeur) if valeur is not None else None


def ecrire(r: redis.Redis, cles: Cles, empreinte: str, reponse: dict, duree: int) -> None:
    """La valeur est lue et écrite en bloc : une STRING contenant du JSON suffit."""
    r.set(cles.cache_reponse(empreinte), json.dumps(reponse, ensure_ascii=False), ex=duree)


def duree_restante(r: redis.Redis, cles: Cles, empreinte: str) -> int:
    """Secondes avant expiration ; -2 si la clé n'existe pas (ou plus)."""
    return r.ttl(cles.cache_reponse(empreinte))


def invalider_modele(r: redis.Redis, cles: Cles, modele_id: str) -> int:
    """Rend caduques toutes les réponses en cache d'un modèle. Renvoie la nouvelle génération."""
    return incr(r, cles.cache_generation(modele_id))


def supprimer(r: redis.Redis, cles: Cles, empreinte: str) -> int:
    return r.delete(cles.cache_reponse(empreinte))
