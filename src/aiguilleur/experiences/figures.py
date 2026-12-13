"""Figures des expériences : un seul style pour tout le rapport.

Principes appliqués :
  - la forme suit la question (barres pour comparer des grandeurs, courbes pour une évolution) ;
  - un seul axe des ordonnées par figure, jamais deux échelles superposées ;
  - traits fins, grille discrète, pas de cadre ; le titre dit ce qui est montré, pas la conclusion ;
  - couleurs prises dans un ordre fixe, dans une palette vérifiée pour les daltoniens ; le texte
    reste en noir ou en gris, et chaque série est nommée au bout de sa courbe ou dans une légende ;
  - chaque figure a son tableau de valeurs (fichier CSV du même nom dans `resultats/`).
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.path import Path as Trace  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from .mesures import FIGURES  # noqa: E402

SURFACE, ENCRE, ENCRE_2 = "#ffffff", "#191919", "#666666"
GRILLE, AXE, CONTEXTE = "#e7e7e7", "#c2c2c2", "#c2c2c2"
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]        # ordre fixe : bleu, orange, turquoise, jaune
TRAIT, MARQUEUR, ANNEAU = 1.5, 6.5, 1.5                      # points typographiques
EPAISSEUR_BARRE, RAYON = 13.0, 3.0

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": AXE, "axes.labelcolor": ENCRE_2,
    "xtick.color": ENCRE_2, "ytick.color": ENCRE_2, "text.color": ENCRE, "figure.facecolor": SURFACE,
    "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE, "axes.titlesize": 10.5,
})


def fr(valeur: float, decimales: int | None = None) -> str:
    """Nombre écrit à la française : virgule décimale, espace des milliers."""
    if decimales is None:
        decimales = 0 if abs(valeur) >= 100 or float(valeur).is_integer() else (1 if abs(valeur) >= 10 else 2)
    return f"{valeur:,.{decimales}f}".replace(",", " ").replace(".", ",")


def fr_axe(valeur: float) -> str:
    """Graduation d'un axe : au plus deux décimales, sans zéro final (0,1 ; 1,5 ; 2 000)."""
    texte = f"{valeur:,.2f}".rstrip("0").rstrip(".")
    return texte.replace(",", "\u202f").replace(".", ",").replace("-", "\u2212")


def figure(titre: str, sous_titre: str = "", largeur: float = 7.0, hauteur: float = 3.5,
           marges: tuple[float, float, float, float] = (0.09, 0.14, 0.86, 0.60), log_x: bool = False,
           log_y: bool = False):
    """Une figure et son axe, titre et sous-titre alignés à gauche. `marges` = (gauche, bas, largeur, hauteur).

    Les échelles logarithmiques se demandent ici, avant tout tracé : le placement des étiquettes en dépend.
    """
    fig = plt.figure(figsize=(largeur, hauteur), dpi=200)
    ax = fig.add_axes(marges)
    if log_x:
        ax.set_xscale("log")
    if log_y:
        ax.set_yscale("log")
    fig.text(marges[0], 0.955, titre, fontsize=10.5, fontweight="bold", color=ENCRE, ha="left", va="top")
    if sous_titre:
        fig.text(marges[0], 0.955 - 0.075 * 3.5 / hauteur, sous_titre, fontsize=8.5, color=ENCRE_2, ha="left", va="top")
    for cote in ("top", "right", "left"):
        ax.spines[cote].set_visible(False)
    ax.spines["bottom"].set_color(AXE)
    ax.spines["bottom"].set_linewidth(0.8)
    ax.tick_params(axis="both", which="both", length=0, labelsize=8.5, pad=4)
    ax.grid(axis="y", color=GRILLE, linewidth=0.8)
    ax.set_axisbelow(True)
    return fig, ax


def axes_francais(ax, x: bool = True, y: bool = True) -> None:
    formateur = FuncFormatter(lambda v, _: fr_axe(v))
    if x:
        ax.xaxis.set_major_formatter(formateur)
    if y:
        ax.yaxis.set_major_formatter(formateur)


def _rectangle_arrondi(ax, x0: float, x1: float, y0: float, y1: float, cote: str, couleur: str) -> None:
    """Rectangle dont seul le côté « donnée » est arrondi ; le côté de la ligne de base reste droit."""
    px = ax.figure.dpi / 72.0
    vers_ecran, vers_donnees = ax.transData.transform, ax.transData.inverted().transform
    (a, b), (c, d) = vers_ecran((x0, y0)), vers_ecran((x1, y1))
    gauche, droite, bas, haut = min(a, c), max(a, c), min(b, d), max(b, d)
    r = min(RAYON * px, (droite - gauche) / 2 if cote == "haut" else (haut - bas) / 2,
            (haut - bas) if cote == "haut" else (droite - gauche))
    if cote == "droite":
        points = [(gauche, bas), (droite - r, bas), (droite, bas), (droite, bas + r), (droite, haut - r),
                  (droite, haut), (droite - r, haut), (gauche, haut), (gauche, bas)]
    else:
        points = [(gauche, bas), (gauche, haut - r), (gauche, haut), (gauche + r, haut), (droite - r, haut),
                  (droite, haut), (droite, haut - r), (droite, bas), (gauche, bas)]
    codes = [Trace.MOVETO, Trace.LINETO, Trace.CURVE3, Trace.CURVE3, Trace.LINETO, Trace.CURVE3, Trace.CURVE3,
             Trace.LINETO, Trace.CLOSEPOLY]
    ax.add_patch(PathPatch(Trace(vers_donnees(points), codes), facecolor=couleur, edgecolor="none", zorder=3))


def barres_horizontales(ax, noms: list[str], valeurs: list[float], etiquettes: list[str] | None = None,
                        reperes: list[float] | None = None, couleur: str = SERIES[0], maximum: float | None = None,
                        nom_du_repere: str = "") -> None:
    """Une barre fine par ligne, le nom au-dessus, la valeur au bout. `reperes` : un trait fin jusqu'à une seconde valeur."""
    n = len(noms)
    borne = maximum or max(list(valeurs) + list(reperes or [])) * 1.22
    ax.set_xlim(0, borne)
    ax.set_ylim(n - 0.45, -0.75)
    ax.set_yticks([])
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRILLE, linewidth=0.8)
    px = ax.figure.dpi / 72.0
    demi = EPAISSEUR_BARRE * px / 2 / abs(ax.transData.transform((0, 1))[1] - ax.transData.transform((0, 0))[1])
    for i, (nom, valeur) in enumerate(zip(noms, valeurs)):
        ax.text(0, i - demi - 0.10, nom, ha="left", va="bottom", fontsize=8.5, color=ENCRE)
        _rectangle_arrondi(ax, 0, max(valeur, borne * 0.002), i - demi, i + demi, "droite", couleur)
        fin = valeur
        if reperes:
            fin = max(valeur, reperes[i])
            ax.plot([valeur, reperes[i]], [i, i], color=ENCRE_2, linewidth=0.9, zorder=2, solid_capstyle="butt")
            ax.plot([reperes[i]], [i], marker="|", color=ENCRE_2, markersize=7, markeredgewidth=0.9, zorder=2)
        ax.text(fin + borne * 0.012, i, (etiquettes[i] if etiquettes else fr(valeur)), ha="left", va="center",
                fontsize=8.5, color=ENCRE)
    if reperes and nom_du_repere:
        ax.text(borne, n - 0.5, nom_du_repere, ha="right", va="bottom", fontsize=7.5, color=ENCRE_2)


def colonnes_groupees(ax, groupes: list[str], series: dict[str, list[float]], etiqueter: bool = True,
                      format_valeur=fr) -> None:
    """Colonnes fines regroupées : un groupe par abscisse, une couleur par série (ordre fixe), légende au-dessus."""
    n, k = len(groupes), len(series)
    px = ax.figure.dpi / 72.0
    ax.set_xlim(-0.6, n - 0.4)
    sommet = max(max(v) for v in series.values())
    ax.set_ylim(0, sommet * 1.18)
    ax.set_xticks(range(n), groupes)
    largeur = EPAISSEUR_BARRE * px / abs(ax.transData.transform((1, 0))[0] - ax.transData.transform((0, 0))[0])
    ecart = 2 * px / abs(ax.transData.transform((1, 0))[0] - ax.transData.transform((0, 0))[0])
    total = k * largeur + (k - 1) * ecart
    for j, (nom, valeurs) in enumerate(series.items()):
        for i, valeur in enumerate(valeurs):
            x0 = i - total / 2 + j * (largeur + ecart)
            _rectangle_arrondi(ax, x0, x0 + largeur, 0, max(valeur, sommet * 0.004), "haut", SERIES[j])
            if etiqueter:
                ax.text(x0 + largeur / 2, valeur + sommet * 0.02, format_valeur(valeur), ha="center", va="bottom",
                        fontsize=7.5, color=ENCRE)
        ax.plot([], [], marker="s", linestyle="none", markersize=6, color=SERIES[j], label=nom)
    if k > 1:
        ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=k, frameon=False, fontsize=8.5, handletextpad=0.3,
                  columnspacing=1.4, borderaxespad=0.2, labelcolor=ENCRE_2)


def courbes(ax, x: list[float], series: dict[str, list[float]], couleurs: list[str] | None = None,
            marqueurs: bool = True, escalier: bool = False, etiquettes_de_fin: bool = True,
            format_valeur=None, decalages: dict[str, float] | None = None, colonnes_de_legende: int | None = None) -> None:
    """Une courbe par série. Chaque courbe est nommée à son extrémité ; si deux noms se toucheraient, une légende les remplace."""
    couleurs = couleurs or SERIES
    for j, (nom, y) in enumerate(series.items()):
        style = {"color": couleurs[j], "linewidth": TRAIT, "solid_capstyle": "round", "solid_joinstyle": "round",
                 "zorder": 3 + j, "label": nom}
        xs = x[nom] if isinstance(x, dict) else x
        if escalier:
            ax.step(xs, y, where="post", **style)
        else:
            ax.plot(xs, y, **style)
        if marqueurs:
            ax.plot(xs, y, linestyle="none", marker="o", markersize=MARQUEUR, markerfacecolor=couleurs[j],
                    markeredgecolor=SURFACE, markeredgewidth=ANNEAU, zorder=4 + j)
    ax.figure.canvas.draw()
    fins = {}
    for nom, y in series.items():
        xs = x[nom] if isinstance(x, dict) else x
        fins[nom] = ax.transData.transform((xs[-1], y[-1]))
    hauteurs = sorted(p[1] for p in fins.values())
    serres = any(b - a < 11 * ax.figure.dpi / 72 for a, b in zip(hauteurs, hauteurs[1:]))
    if etiquettes_de_fin and len(series) > 1 and not serres:
        for nom, y in series.items():
            xs = x[nom] if isinstance(x, dict) else x
            texte = nom if format_valeur is None else f"{nom} · {format_valeur(y[-1])}"
            ax.annotate(texte, (xs[-1], y[-1]), xytext=(7, (decalages or {}).get(nom, 0)), textcoords="offset points",
                        ha="left", va="center", fontsize=8.5, color=ENCRE, annotation_clip=False)
    elif len(series) > 1:
        ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=colonnes_de_legende or len(series), frameon=False, fontsize=8.5,
                  handlelength=1.4, columnspacing=1.4, borderaxespad=0.2, labelcolor=ENCRE_2)


def points_par_ligne(ax, noms: list[str], series: dict[str, list[float]], etiqueter: str | None = None,
                     format_valeur=fr) -> None:
    """Une ligne par catégorie, un point par série sur un axe commun ; un trait gris relie les points d'une ligne.

    `etiqueter` : nom de la série dont la valeur est écrite à côté du point (une seule, pour ne pas charger).
    """
    n = len(noms)
    ax.set_ylim(n - 0.55, -0.75)
    ax.set_yticks([])
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", color=GRILLE, linewidth=0.8)
    for i, nom in enumerate(noms):
        valeurs = [v[i] for v in series.values()]
        ax.plot([min(valeurs), max(valeurs)], [i, i], color=CONTEXTE, linewidth=1.0, zorder=2)
        ax.text(0, i - 0.20, nom, transform=ax.get_yaxis_transform(), ha="left", va="bottom", fontsize=8.5, color=ENCRE)
    for j, (nom_de_serie, valeurs) in enumerate(series.items()):
        ax.plot(valeurs, range(n), linestyle="none", marker="o", markersize=MARQUEUR + 0.5, markerfacecolor=SERIES[j],
                markeredgecolor=SURFACE, markeredgewidth=ANNEAU, zorder=4 + j, label=nom_de_serie)
        if nom_de_serie == etiqueter:
            for i, valeur in enumerate(valeurs):
                ax.annotate(format_valeur(valeur), (max(v[i] for v in series.values()), i), xytext=(8, 0),
                            textcoords="offset points", ha="left", va="center", fontsize=8.5, color=ENCRE)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=len(series), frameon=False, fontsize=8.5, handletextpad=0.2,
              columnspacing=1.4, borderaxespad=0.2, labelcolor=ENCRE_2)


def repere_horizontal(ax, y: float, texte: str, a_droite: bool = False) -> None:
    """Une valeur de référence (quota, plafond) : trait gris plein et son nom, sans couleur de série."""
    ax.axhline(y, color=ENCRE_2, linewidth=0.9, zorder=2)
    ax.annotate(texte, (1.0 if a_droite else 0.0, y), xycoords=("axes fraction", "data"), xytext=(0, 3),
                textcoords="offset points", ha="right" if a_droite else "left", va="bottom", fontsize=8, color=ENCRE_2)


def enregistrer(fig, nom: str) -> Path:
    FIGURES.mkdir(parents=True, exist_ok=True)
    chemin = FIGURES / f"{nom}.png"
    fig.savefig(chemin, dpi=200)
    plt.close(fig)
    return chemin
