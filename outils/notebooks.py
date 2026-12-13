#!/usr/bin/env python3
"""Construit puis exécute les notebooks du projet.

Chaque notebook est écrit dans `notebooks/sources/<nom>.py`, au format « pourcent » :

    # %% [markdown]
    # Texte en Markdown (le « # » de début de ligne est retiré)
    # %%
    code_python()

Ce script en fait un fichier .ipynb, l'exécute cellule par cellule sur les deux bases, et
enregistre les sorties dans le fichier (c'est le notebook exécuté que demande le sujet).

    outils/notebooks.py                 tous les notebooks
    outils/notebooks.py 01 03           seulement ceux dont le nom commence par 01 ou 03
    outils/notebooks.py --sans-execution
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import nbformat
from nbclient import NotebookClient

RACINE = Path(__file__).resolve().parents[1]
SOURCES = RACINE / "notebooks" / "sources"
SORTIE = RACINE / "notebooks"


def construire(source: Path) -> nbformat.NotebookNode:
    cellules, genre, tampon = [], None, []

    def clore() -> None:
        texte = "\n".join(tampon).strip("\n")
        if genre == "markdown":
            texte = "\n".join(l[2:] if l.startswith("# ") else l.lstrip("#") for l in texte.splitlines())
            cellules.append(nbformat.v4.new_markdown_cell(texte))
        elif genre == "code" and texte.strip():
            cellules.append(nbformat.v4.new_code_cell(texte))

    for ligne in source.read_text(encoding="utf-8").splitlines():
        if ligne.startswith("# %%"):
            if genre:
                clore()
            genre, tampon = ("markdown" if "[markdown]" in ligne else "code"), []
        elif genre:
            tampon.append(ligne)
    if genre:
        clore()
    carnet = nbformat.v4.new_notebook(cells=cellules)
    carnet.metadata["kernelspec"] = {"name": "python3", "display_name": "Python 3", "language": "python"}
    carnet.metadata["language_info"] = {"name": "python"}
    return carnet


def principal() -> int:
    analyseur = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    analyseur.add_argument("prefixes", nargs="*", help="débuts de nom des notebooks à traiter (tous par défaut)")
    analyseur.add_argument("--sans-execution", action="store_true")
    args = analyseur.parse_args()
    sources = [s for s in sorted(SOURCES.glob("*.py")) if not args.prefixes or any(s.name.startswith(p) for p in args.prefixes)]
    if not sources:
        print("Aucun notebook ne correspond.")
        return 1
    for source in sources:
        carnet = construire(source)
        cible = SORTIE / (source.stem + ".ipynb")
        debut = time.perf_counter()
        if not args.sans_execution:
            NotebookClient(carnet, timeout=1800, kernel_name="python3", extra_arguments=["--log-level=ERROR"], resources={"metadata": {"path": str(SORTIE)}}).execute()
        nbformat.write(carnet, cible)
        code = [c for c in carnet.cells if c.cell_type == "code"]
        erreurs = sum(1 for c in code for o in c.get("outputs", []) if o.get("output_type") == "error")
        print(f"{cible.relative_to(RACINE)}  {len(carnet.cells)} cellules dont {len(code)} de code, "
              f"{erreurs} erreur(s), {time.perf_counter() - debut:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(principal())
