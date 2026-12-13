"""Formes de commandes que redis-py n'émet pas telles que le cours les écrit."""

from __future__ import annotations


def incr(client, cle: str):
    """`INCR cle` : ajoute 1 et renvoie la nouvelle valeur.

    La méthode `incr()` de redis-py envoie `INCRBY cle 1`, qui fait la même chose ; on envoie la
    commande telle qu'on la nomme. `client` est un client Redis ou une transaction en constitution.
    """
    return client.execute_command("INCR", cle)


def zrange_decroissant(client, cle: str, debut: int, fin: int, avec_scores: bool = True):
    """`ZRANGE cle debut fin REV [WITHSCORES]` : du score le plus élevé au plus faible.

    Avec `desc=True`, redis-py enverrait ZREVRANGE, ancienne écriture de la même lecture. On envoie
    la forme actuelle. `client` est un client Redis ou une transaction en cours de constitution.
    """
    morceaux = ["ZRANGE", cle, debut, fin, "REV"] + (["WITHSCORES"] if avec_scores else [])
    return client.execute_command(*morceaux, withscores=avec_scores, score_cast_func=float)
