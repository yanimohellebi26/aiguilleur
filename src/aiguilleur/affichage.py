"""Mise en forme des sorties de la ligne de commande et des notebooks : titres, tableaux, traces."""

from __future__ import annotations

import os
import sys
import textwrap
from decimal import Decimal

GRAS, PALE, ROUGE, VERT, JAUNE, BLEU, MAGENTA, CYAN = "1", "2", "31", "32", "33", "34", "35", "36"
COULEUR_DES_BASES = {"Redis": ROUGE, "Cassandra": CYAN, "Fournisseur": JAUNE, "Passerelle": PALE}


def couleurs() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def style(texte, *codes: str) -> str:
    return f"\033[{';'.join(codes)}m{texte}\033[0m" if codes and couleurs() else str(texte)


def titre(texte: str) -> None:
    print("\n" + style(f"== {texte} ==", GRAS))


def sous_titre(texte: str) -> None:
    print("\n" + style(f"-- {texte}", GRAS))


def note(texte: str) -> None:
    for ligne in textwrap.wrap(texte, 96, break_on_hyphens=False) or [""]:
        print(style("  " + ligne, PALE))


def requete(base: str, texte: str) -> None:
    """Affiche une requête CQL ou une commande Redis telle qu'elle est exécutée."""
    etiquette = style(f"{base:>9} ›", GRAS, COULEUR_DES_BASES.get(base, GRAS))
    lignes = [" ".join(l.split()) for l in texte.strip().splitlines() if l.strip()]
    for i, ligne in enumerate(lignes):
        print(f"{etiquette if i == 0 else ' ' * 11} {ligne}")


def cellule(valeur) -> str:
    if valeur is None:
        return "—"
    if isinstance(valeur, bool):
        return "oui" if valeur else "non"
    if isinstance(valeur, float):
        return f"{valeur:.2f}".replace(".", ",")
    if isinstance(valeur, Decimal):
        return str(valeur).replace(".", ",")
    if isinstance(valeur, (set, frozenset, list, tuple)):
        return ", ".join(sorted(map(str, valeur))) if isinstance(valeur, (set, frozenset)) else ", ".join(map(str, valeur))
    if isinstance(valeur, dict):
        return ", ".join(f"{k}={v}" for k, v in valeur.items())
    return str(valeur)


def tableau(lignes: list, entetes: list[str], largeurs_max: dict[str, int] | None = None, a_droite: tuple[str, ...] = ()) -> None:
    """Affiche un tableau aligné. Les cellules trop longues sont repliées sur plusieurs lignes."""
    largeurs_max = largeurs_max or {}
    textes = [[cellule(v) for v in ligne] for ligne in lignes]
    largeurs = []
    for i, entete in enumerate(entetes):
        largeur = max([len(entete)] + [len(t[i]) for t in textes])
        largeurs.append(min(largeur, largeurs_max.get(entete, 60)))
    droite = [e in a_droite or all(_est_nombre(t[i]) for t in textes if t[i] != "—") and bool(textes) for i, e in enumerate(entetes)]
    print("  " + "  ".join(style(e.rjust(l) if d else e.ljust(l), GRAS, CYAN) for e, l, d in zip(entetes, largeurs, droite)))
    print("  " + "  ".join("─" * l for l in largeurs))
    for texte in textes:
        replis = [textwrap.wrap(c, l, break_on_hyphens=False) or [""] for c, l in zip(texte, largeurs)]
        for rang in range(max(len(x) for x in replis)):
            morceaux = [(x[rang] if rang < len(x) else "") for x in replis]
            print("  " + "  ".join(m.rjust(l) if d else m.ljust(l) for m, l, d in zip(morceaux, largeurs, droite)).rstrip())
    if not textes:
        print(style("  (aucune ligne)", PALE))


def _est_nombre(texte: str) -> bool:
    nettoye = texte.replace(",", ".").replace(" ", "").replace("€", "").replace("%", "").replace("ms", "").replace("s", "")
    try:
        float(nettoye)
        return True
    except ValueError:
        return False


def fiche(paires: list[tuple[str, object]]) -> None:
    """Affiche une liste « champ : valeur »."""
    largeur = max(len(nom) for nom, _ in paires)
    for nom, valeur in paires:
        replis = textwrap.wrap(cellule(valeur), 96 - largeur, break_on_hyphens=False) or [""]
        print(f"  {style(nom.ljust(largeur), CYAN)}  {replis[0]}")
        for suite in replis[1:]:
            print(f"  {' ' * largeur}  {suite}")


def trace(operations: list) -> None:
    """Affiche la trace d'un appel : pour chaque étape, la base, l'opération, son résultat, sa durée."""
    for numero, op in enumerate(operations, start=1):
        couleur = COULEUR_DES_BASES.get(op.base, GRAS)
        replis = textwrap.wrap(op.operation, 70, break_on_hyphens=False) or [""]
        duree = f"{op.duree_ms:7.2f} ms".replace(".", ",")
        print(f"  {numero:>2}  {style(op.base.ljust(11), GRAS, couleur)} {replis[0].ljust(70)} {style(duree, PALE)}")
        for suite in replis[1:]:
            print(f"      {' ' * 11} {suite}")
        if op.resultat:
            for i, ligne in enumerate(textwrap.wrap(op.resultat, 76, break_on_hyphens=False)):
                print(f"      {' ' * 11} {style(('→ ' if i == 0 else '  ') + ligne, PALE)}")


def verdict(rep) -> None:
    """Affiche en une ligne l'issue d'un appel."""
    couleur = {"servi": VERT, "cache": CYAN, "refuse": ROUGE, "erreur": JAUNE}[rep.verdict]
    texte = {"servi": "SERVI", "cache": "SERVI PAR LE CACHE", "refuse": "REFUSÉ", "erreur": "ERREUR"}[rep.verdict]
    details = []
    if rep.motif:
        details.append(rep.motif)
    if rep.modele_servi:
        details.append(f"modèle {rep.modele_servi}")
    if rep.accepte:
        details.append(f"{rep.tokens_entree} + {rep.tokens_sortie} tokens")
        details.append(f"coût {rep.cout} €".replace(".", ","))
    if rep.latence_ms:
        reel = any(op.operation.startswith(f"appel de {rep.modele_servi} ") and "(réel)" in op.operation for op in rep.trace)
        details.append(f"modèle : {rep.latence_ms} ms ({'mesuré' if reel else 'simulé'})")
    print("  " + style(f" {texte} ", GRAS, couleur, "7") + "  " + " · ".join(details))
    suite = [f"passerelle et bases : {rep.passerelle_ms:.1f} ms".replace(".", ",")]
    if rep.quota_restant is not None:
        suite.append(f"quota restant : {rep.quota_restant}")
    if rep.budget_restant is not None:
        suite.append(f"budget restant : {rep.budget_restant} €".replace(".", ","))
    print(style("  " + " · ".join(suite), PALE))
    if rep.essais and len(rep.essais) > 1:
        print(style("  essais : " + " → ".join(rep.essais), PALE))


COULEUR_DES_SPANS = {"agent": MAGENTA, "etape": BLEU, "llm": JAUNE, "outil": CYAN}


def arbre_de_trace(noeuds: list) -> None:
    """Affiche l'arbre d'une trace d'agent : `noeuds` est la liste à plat de services.traces.Noeud."""
    from .services.traces import branche
    for n in noeuds:
        s = n.span
        nom = (s.modele or s.nom) if s.type == "llm" else s.nom
        details = []
        if s.type == "agent" or (s.type == "etape" and s.acteur):
            details.append(s.acteur or "")
        if s.type == "llm":
            details.append(f"{s.tokens} tokens · {cellule(s.cout)} €" + (" · cache" if s.attributs.get("verdict") == "cache" else ""))
        alerte = {"erreur": f"échec : {s.erreur}", "refuse": f"refusé : {s.erreur}", "en_cours": "en cours"}.get(s.statut)
        dessin = branche(n)
        marge = " " * max(1, 50 - len(dessin) - len(nom))
        ligne = (f"  {style(s.type.ljust(6), GRAS, COULEUR_DES_SPANS.get(s.type, GRAS))} {style(dessin, PALE)}{nom}{marge}"
                 f"{style(f'{s.duree_ms:>6} ms', PALE)}")
        if details:
            ligne += "  " + style(" · ".join(d for d in details if d), PALE)
        if alerte:
            ligne += "  " + style(alerte, ROUGE if s.statut != "en_cours" else JAUNE)
        print(ligne)
