"""Construit le site de relecture dans site/dist : pages statiques, sans serveur ni base.

Entrées : site/modele (page, feuille de style, script), site/enregistrement.json (produit par
`./aiguilleur vitrine enregistrer`), les polices et l'icône de l'interface. Sortie : site/dist, prêt à
publier tel quel sur n'importe quel hébergement de fichiers statiques.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from aiguilleur.vitrine import panneau
from aiguilleur.vitrine.enregistrement import FICHIER, RACINE, verifier_publiable

MODELE = RACINE / "site" / "modele"
SORTIE = RACINE / "site" / "dist"
STATIQUE = RACINE / "interface" / "static"


def construire(sortie: Path = SORTIE) -> Path:
    if not FICHIER.exists():
        raise SystemExit(f"{FICHIER.relative_to(RACINE)} manque : lancez d'abord ./aiguilleur vitrine enregistrer")
    donnees = json.loads(FICHIER.read_text(encoding="utf-8"))
    donnees["schema"] = panneau.schema_svg()
    a, m, j = donnees["enregistre_le"][:10].split("-")
    enregistre_le = f"{j}/{m}/{a} à {donnees['enregistre_le'][11:16]} UTC"

    if sortie.exists():
        shutil.rmtree(sortie)
    (sortie / "polices").mkdir(parents=True)
    script = "window.AIGUILLEUR = " + json.dumps(donnees, ensure_ascii=False, separators=(",", ":")) + ";\n"
    version = hashlib.sha256((script + (MODELE / "app.js").read_text(encoding="utf-8")
                              + (MODELE / "style.css").read_text(encoding="utf-8")).encode()).hexdigest()[:10]
    page = (MODELE / "index.html").read_text(encoding="utf-8")
    page = page.replace("{{ENREGISTRE_LE}}", enregistre_le).replace("{{VERSION}}", version)
    (sortie / "index.html").write_text(page, encoding="utf-8")
    (sortie / "donnees.js").write_text(script, encoding="utf-8")
    for nom in ("app.js", "style.css"):
        shutil.copy(MODELE / nom, sortie / nom)
    shutil.copy(STATIQUE / "aiguille.svg", sortie / "aiguille.svg")
    for police in (STATIQUE / "polices").iterdir():
        shutil.copy(police, sortie / "polices" / police.name)
    (sortie / "vercel.json").write_text(json.dumps({
        "headers": [{"source": "/polices/(.*)", "headers": [{"key": "Cache-Control", "value": "public, max-age=31536000, immutable"}]},
                    {"source": "/(.*)", "headers": [{"key": "X-Content-Type-Options", "value": "nosniff"},
                                                    {"key": "Referrer-Policy", "value": "no-referrer"}]}]}, indent=2) + "\n",
        encoding="utf-8")

    fichiers = sorted(p for p in sortie.rglob("*") if p.is_file())
    for p in fichiers:
        if p.suffix in {".html", ".js", ".css", ".json", ".svg", ".txt"}:
            verifier_publiable(p.read_text(encoding="utf-8"))
    assert not any(p.name.upper().startswith("PLAN") for p in fichiers)
    total = sum(p.stat().st_size for p in fichiers)
    for p in fichiers:
        print(f"  {p.relative_to(sortie)!s:<48} {p.stat().st_size / 1024:8.1f} Kio")
    nom = sortie.relative_to(RACINE) if sortie.is_relative_to(RACINE) else sortie
    print(f"site construit : {nom}, {len(fichiers)} fichiers, {total / 1024:.0f} Kio ; "
          "contrôle : aucune clé d'API, aucune adresse, aucun secret")
    return sortie
