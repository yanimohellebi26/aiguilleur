#!/usr/bin/env python3
"""Affiche en texte les sorties d'un notebook exécuté : `outils/voir_notebook.py notebooks/01_….ipynb [lignes par cellule]`."""
import sys

import nbformat

carnet = nbformat.read(sys.argv[1], as_version=4)
limite = int(sys.argv[2]) if len(sys.argv) > 2 else 40
numero = 0
for cellule in carnet.cells:
    if cellule.cell_type != "code":
        continue
    numero += 1
    print(f"\n──── cellule de code {numero} : {cellule.source.splitlines()[0][:80]}")
    for sortie in cellule.get("outputs", []):
        if sortie.output_type == "stream":
            lignes = sortie.text.splitlines()
        elif sortie.output_type == "error":
            lignes = [f"ERREUR {sortie.ename}: {sortie.evalue}"]
        else:
            donnees = sortie.get("data", {})
            lignes = (donnees.get("text/plain", "") or "").splitlines() if "image/png" not in donnees else ["<figure>"]
        for ligne in lignes[:limite]:
            print("   " + ligne)
        if len(lignes) > limite:
            print(f"   … ({len(lignes) - limite} lignes de plus)")
