"""Calculs de coût.

Cassandra conserve des euros en `decimal` (valeur exacte). Redis compte en micro-euros entiers :
un appel coûte souvent moins d'un millième d'euro, et un compteur entier s'incrémente sans erreur
d'arrondi (INCRBY, HINCRBY), ce qu'un flottant ne garantit pas.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

MICRO = Decimal("0.000001")
MILLION = Decimal(1_000_000)


def en_micros(euros: Decimal | float | int | str) -> int:
    return int((Decimal(str(euros)) / MICRO).to_integral_value(rounding=ROUND_HALF_UP))


def en_euros(micros: int | str) -> Decimal:
    return (Decimal(int(micros)) * MICRO).quantize(MICRO)


def cout_appel(prix_entree: Decimal, prix_sortie: Decimal, tokens_entree: int, tokens_sortie: int) -> Decimal:
    """Coût en euros : les prix sont exprimés par million de tokens."""
    brut = (Decimal(tokens_entree) * prix_entree + Decimal(tokens_sortie) * prix_sortie) / MILLION
    return brut.quantize(MICRO, rounding=ROUND_HALF_UP)


def prix_mixte(prix_entree: Decimal, prix_sortie: Decimal) -> Decimal:
    """Prix de comparaison par million de tokens, pour trois tokens lus contre un produit."""
    return ((3 * prix_entree + prix_sortie) / 4).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def fr(valeur) -> str:
    """Écriture française d'un nombre : virgule décimale."""
    return str(valeur).replace(".", ",")


def texte(micros: int | str) -> str:
    """Un montant en micro-euros, écrit en euros : 733 → « 0,000733 € »."""
    return f"{fr(en_euros(micros))} €"


def afficher_euros(montant: Decimal | int | float, decimales: int = 4) -> str:
    return f"{Decimal(str(montant)):.{decimales}f} €".replace(".", ",")
