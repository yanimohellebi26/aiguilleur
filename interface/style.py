"""Couleurs, petits éléments de mise en page et réglages communs des graphes de l'interface.

Les couleurs viennent de .streamlit/config.toml (thème) ; ce module ne garde que ce que le thème ne
couvre pas : la couleur de chaque base dans les tableaux, le format français des nombres dans les
graphes, et quelques retouches de style.
"""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

ENCRE, ENCRE_2, GRILLE, AXE = "#1c2621", "#5b6660", "#e3e8e5", "#c4ccc7"
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]          # ordre fixe, celui des figures du rapport
BASES = {"Redis": "#f47230", "Cassandra": "#257de0", "Fournisseur": "#00b894"}
STATUTS = {"ok": "#1e8e5a", "cache": "#257de0", "refus": "#c77700", "erreur": "#c8352e"}

FRANCAIS = alt.Locale(number=alt.NumberLocale(decimal=",", thousands=" ", grouping=[3], currency=["", " €"]))

CSS = """
<style>
/* chiffres clés : libellé discret, valeur en chiffres tabulaires */
[data-testid="stMetricLabel"] p { color: #5b6660; font-size: 0.86rem; }
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }
/* tableaux : chiffres alignés */
[data-testid="stTable"] td { font-variant-numeric: tabular-nums; }
/* titre de la barre latérale, comme une plaque de poste */
[data-testid="stSidebarNav"] header, [data-testid="stNavSectionHeader"] { letter-spacing: 0.02em; }
.aiguilleur-sous-titre { color: #5b6660; margin: -0.6rem 0 1.2rem 0; max-width: 62rem; line-height: 1.5; }
.aiguilleur-pastille { display: inline-block; padding: 0.05rem 0.55rem; border-radius: 0.3rem; font-size: 0.85rem;
                       font-weight: 600; margin-right: 0.35rem; }
</style>
"""


def appliquer() -> None:
    """Retouches de style, une fois par page."""
    st.html(CSS)


def entete(titre: str, texte: str) -> None:
    """Titre de l'écran et une phrase qui dit ce qu'on y voit."""
    st.header(titre, anchor=False)
    st.html(f'<p class="aiguilleur-sous-titre">{texte}</p>')


def pastille(texte: str, couleur: str) -> str:
    """Petite étiquette colorée (texte blanc), pour un verdict ou un état."""
    return f'<span class="aiguilleur-pastille" style="background:{couleur};color:#fff">{texte}</span>'


def tableau_par_base(df: pd.DataFrame, colonne: str = "base"):
    """Un tableau dont chaque ligne porte, à gauche de sa base, un trait à la couleur de cette base."""
    def trait(valeur):
        couleur = BASES.get(valeur)
        return f"border-left: 4px solid {couleur}; padding-left: 0.6rem" if couleur else ""
    return df.style.map(trait, subset=[colonne]).hide(axis="index")


def dessin(svg: str) -> None:
    """Un dessin SVG dans la page (st.html retire les SVG ; st.markdown les garde, sur une seule ligne)."""
    st.markdown(svg.replace("\n", ""), unsafe_allow_html=True)


def graphe(chart: alt.TopLevelMixin, hauteur: int | None = None) -> None:
    """Affiche un graphe Altair : nombres à la française, sans cadre ; la hauteur est celle du tracé,
    titre et légende en plus (autosize fit-x : seule la largeur suit la page)."""
    if hauteur:
        chart = chart.properties(height=hauteur)
    chart = chart.properties(autosize=alt.AutoSizeParams(type="fit-x", contains="padding"))
    st.altair_chart(chart.configure(locale=FRANCAIS).configure_view(stroke=None)
                    .configure_axis(labelFontSize=12, titleFontSize=12, titleFontWeight=500, labelColor=ENCRE_2,
                                    titleColor=ENCRE_2, gridColor=GRILLE, domainColor=AXE, tickColor=AXE)
                    .configure_legend(labelFontSize=12, labelColor=ENCRE, titleColor=ENCRE_2, orient="top"),
                    width="stretch")
