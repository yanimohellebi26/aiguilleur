"""Expérience 3 — Index multicritères dans Redis : ce qu'ils font gagner, ce qu'ils coûtent.

Question. Le catalogue est un ensemble de fiches (HASH). Pour retrouver des modèles par leurs
propriétés, l'application tient elle-même des index (SET, ZSET). Combien cela fait-il gagner à la
lecture, combien cela coûte-t-il à l'écriture, et à partir de quelle taille est-ce utile ?

Protocole.
  Quatre catalogues synthétiques de 24, 100, 1 000 et 10 000 modèles (graine fixe) sont écrits
  sous un préfixe de clés à part, avec la fonction du projet (`remplacer_tout`).
  a) Besoin A — « les dix modèles actifs les moins chers sachant coder » — de quatre façons :
       sans index, fiche par fiche     liste des identifiants, puis un HGETALL par modèle et tri
                                       dans l'application (un aller-retour par fiche) ;
       sans index, une transaction     les mêmes HGETALL dans un seul MULTI … EXEC ;
       intersection d'index            `rechercher` (ZINTERSTORE sur les index, puis ZRANGE) ;
       index combiné                   `moins_chers_pour` (un ZRANGE sur le ZSET des modèles actifs
                                       de la tâche, triés par prix).
     Besoin B — « actifs, sachant coder et raisonner, contexte d'au moins 32 000 tokens, prix
     mixte d'au plus 4 €, les dix meilleurs en qualité » — sans index, puis par intersection
     (l'index combiné ne sait pas répondre à cette question).
     60 mesures par cas (30 pour la lecture fiche par fiche de 10 000 modèles), après échauffement.
     Les réponses des différentes façons sont comparées entre elles.
  b) Écriture : 200 mises à jour d'un modèle par `projeter` (fiche et index dans une transaction)
     contre 200 HSET d'une fiche seule ; nombre d'entrées d'index tenues par modèle.

Limites. Client et serveur sont sur la même machine : un aller-retour coûte quelques dizaines de
microsecondes, bien moins que sur un réseau réel, ce qui avantage la lecture fiche par fiche.
Le client est en Python : une partie du temps de la lecture « sans index » est le décodage des
fiches. Les catalogues synthétiques ont des propriétés tirées uniformément, sans corrélation.
"""

from __future__ import annotations

import dataclasses
import itertools
import random
import time
from decimal import Decimal

from .. import affichage as A
from ..connexions import Contexte
from ..domaine import TACHES, Modele, Tarif
from ..redis_db import catalogue, entretien
from ..redis_db.catalogue import Criteres
from ..redis_db.cles import Cles
from . import figures as F
from .mesures import chronometrer, ecrire_csv, milliers, ms, resume

TITRE = "Index multicritères"
TAILLES = (24, 100, 1_000, 10_000)
FOURNISSEURS = tuple(f"fournisseur-{i:02d}" for i in range(12))

BESOIN_A = Criteres(taches=("code",), tri="prix", limite=10)
BESOIN_B = Criteres(taches=("code", "raisonnement"), contexte_min=32_000, prix_max=4.0, tri="qualite", limite=10)


def catalogue_synthetique(n: int, graine: int = 3) -> list[Modele]:
    tirage = random.Random(f"e3|{n}|{graine}")
    modeles = []
    for i in range(n):
        entree = Decimal(tirage.randint(5, 400)) / 100                   # 0,05 à 4,00 € par million de tokens
        modeles.append(Modele(
            modele_id=f"synth-{i:05d}", fournisseur_id=FOURNISSEURS[i % len(FOURNISSEURS)], nom=f"Modèle synthétique {i}",
            version="1", statut="actif" if tirage.random() < 0.9 else "inactif",
            taches=set(tirage.sample(TACHES, tirage.randint(1, 4))),
            fenetre_contexte=tirage.choice((8_000, 16_000, 32_000, 64_000, 128_000, 200_000)), sortie_max=4096,
            qualite=tirage.randint(40, 95), tarif=Tarif(entree, entree * 4)))
    return modeles


# --- la même recherche, sans index ----------------------------------------------------------------

def _convient(fiche: dict, c: Criteres) -> bool:
    taches = set(fiche["taches"].split(","))
    return (fiche["statut"] == c.statut and set(c.taches) <= taches
            and (c.prix_max is None or float(fiche["prix_mixte"]) <= c.prix_max)
            and (c.contexte_min is None or int(fiche["fenetre_contexte"]) >= c.contexte_min))


def sans_index(r, cles: Cles, c: Criteres, en_une_transaction: bool) -> tuple[list[tuple[str, float]], int]:
    """Lit toutes les fiches et applique les critères dans l'application. Renvoie (résultats, fiches retenues).

    Sans index, il faut au moins la liste des identifiants : elle est lue ici dans le ZSET des prix
    (l'autre moyen serait SCAN, qui n'est pas fait pour répondre à un besoin métier).
    """
    identifiants = r.zrange(cles.idx_prix(), 0, -1)
    if en_une_transaction:
        with r.pipeline() as t:
            for identifiant in identifiants:
                t.hgetall(cles.modele(identifiant))
            fiches = t.execute()
    else:
        fiches = [r.hgetall(cles.modele(identifiant)) for identifiant in identifiants]
    valeur = (lambda f: float(f["prix_mixte"])) if c.tri == "prix" else (lambda f: float(f["qualite"]))
    retenues = [f for f in fiches if _convient(f, c)]
    # Même ordre que Redis : par score, puis par identifiant ; l'ordre entier est inversé pour un tri décroissant.
    retenues.sort(key=lambda f: (valeur(f), f["modele_id"]), reverse=c.tri != "prix")
    return [(f["modele_id"], valeur(f)) for f in retenues[:c.limite]], len(retenues)


def _identifiants(resultat) -> list[str]:
    return [identifiant for identifiant, _ in resultat]


def recherches(r, cles: Cles, n: int) -> list[dict]:
    lignes = []
    lent = n >= 10_000
    reference_a, retenus_a = sans_index(r, cles, BESOIN_A, True)
    reference_b, retenus_b = sans_index(r, cles, BESOIN_B, True)
    facons = [
        ("A", "sans index, fiche par fiche", lambda: sans_index(r, cles, BESOIN_A, False)[0], reference_a, retenus_a,
         30 if lent else 60, f"{n + 1} allers-retours"),
        ("A", "sans index, une transaction", lambda: sans_index(r, cles, BESOIN_A, True)[0], reference_a, retenus_a, 60,
         "2 allers-retours"),
        ("A", "intersection d'index", lambda: catalogue.rechercher(r, cles, BESOIN_A), reference_a, retenus_a, 60,
         "1 aller-retour"),
        ("A", "index combiné", lambda: catalogue.moins_chers_pour(r, cles, "code", 10), reference_a, retenus_a, 60,
         "1 aller-retour"),
        ("B", "sans index, une transaction", lambda: sans_index(r, cles, BESOIN_B, True)[0], reference_b, retenus_b, 60,
         "2 allers-retours"),
        ("B", "intersection d'index", lambda: catalogue.rechercher(r, cles, BESOIN_B), reference_b, retenus_b, 60,
         "1 aller-retour"),
    ]
    for besoin, facon, fonction, reference, retenus, repetitions, echanges in facons:
        identiques = _identifiants(fonction()) == _identifiants(reference)
        durees = chronometrer(fonction, repetitions, 3 if lent else 10)
        lignes.append({"modeles": n, "besoin": besoin, "facon": facon, "echanges_avec_redis": echanges,
                       "modeles_qui_conviennent": retenus, "reponse_identique": "oui" if identiques else "NON",
                       **resume(durees)})
    return lignes


# --- coût d'écriture --------------------------------------------------------------------------------

def commandes_de_projeter(ancien: Modele, nouveau: Modele) -> int:
    """Nombre de commandes envoyées par `projeter` : WATCH, HGETALL, MULTI, retraits, HSET, inscriptions, EXEC."""
    retraits = 2 * len(ancien.taches) + 2
    inscriptions = len(nouveau.taches) * (2 if nouveau.statut == "actif" else 1) + 5
    return 3 + retraits + 1 + inscriptions + 1


def ecritures(r, cles: Cles, modeles: list[Modele]) -> tuple[list[dict], dict]:
    a = next(m for m in modeles if m.statut == "actif" and len(m.taches) == 3)
    b = dataclasses.replace(a, taches=set(list(a.taches)[:2]) | ({"vision"} if "vision" not in a.taches else {"code"}),
                            tarif=Tarif(a.tarif.prix_entree + Decimal("0.10"), a.tarif.prix_sortie), qualite=a.qualite + 1)
    bascule = itertools.cycle([b, a])
    avec_index = chronometrer(lambda: catalogue.projeter(r, cles, next(bascule)), 200, 10)
    hors_index = cles.modele("hors-index")                    # une fiche qui n'est inscrite dans aucun index
    bascule = itertools.cycle([b, a])
    fiche_seule = chronometrer(lambda: r.hset(hors_index, mapping=next(bascule).en_fiche()), 200, 10)
    r.delete(hors_index)
    lignes = [
        {"ecriture": "fiche seule (HSET)", "commandes": 1, **resume(fiche_seule)},
        {"ecriture": "fiche et index (projeter : WATCH, MULTI … EXEC)", "commandes": commandes_de_projeter(a, b),
         **resume(avec_index)},
    ]
    taches = {t for m in modeles for t in m.taches}
    entrees = sum(r.zcard(k) if r.type(k) == "zset" else r.scard(k)
                  for k in catalogue.cles_des_index(cles, taches, set(FOURNISSEURS)))
    cles_d_index = len(catalogue.cles_des_index(cles, taches, set(FOURNISSEURS)))
    return lignes, {"modeles": len(modeles), "cles_d_index": cles_d_index, "entrees_d_index": entrees,
                    "entrees_par_modele": round(entrees / len(modeles), 1)}


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 3. {TITRE}")
    r = ctx.r
    toutes, chargements, ecrit, inventaire = [], [], [], {}
    for n in TAILLES:
        cles = Cles(f"{ctx.cles.p}:e3:{n}")
        modeles = catalogue_synthetique(n)
        debut = time.perf_counter()
        catalogue.remplacer_tout(r, cles, modeles, {t for m in modeles for t in m.taches}, set(FOURNISSEURS))
        chargements.append({"modeles": n, "ecriture_du_catalogue_ms": round((time.perf_counter() - debut) * 1000, 1)})
        toutes += recherches(r, cles, n)
        if n == 1_000:
            ecrit, inventaire = ecritures(r, cles, modeles)
        entretien.vider(r, cles)

    A.sous_titre("a) Besoin A : les dix modèles actifs les moins chers sachant coder")
    A.note("Durée médiane d'une recherche (ms) ; entre parenthèses, le 95e centile.")
    facons_a = ["sans index, fiche par fiche", "sans index, une transaction", "intersection d'index", "index combiné"]

    def cellule(n: int, besoin: str, facon: str) -> str:
        l = next(x for x in toutes if (x["modeles"], x["besoin"], x["facon"]) == (n, besoin, facon))
        return f"{ms(l['mediane_ms'])[:-3]} ({ms(l['p95_ms'])[:-3]})"

    def conviennent(n: int, besoin: str) -> int:
        return next(x["modeles_qui_conviennent"] for x in toutes if (x["modeles"], x["besoin"]) == (n, besoin))

    A.tableau([[milliers(n), milliers(conviennent(n, "A"))] + [cellule(n, "A", f) for f in facons_a] for n in TAILLES],
              ["modèles", "conviennent", "fiche par fiche", "une transaction", "intersection d'index", "index combiné"])
    A.sous_titre("   Besoin B : code et raisonnement, contexte ≥ 32 000, prix ≤ 4 €, dix meilleurs en qualité")
    facons_b = ["sans index, une transaction", "intersection d'index"]
    A.tableau([[milliers(n), milliers(conviennent(n, "B"))] + [cellule(n, "B", f) for f in facons_b] for n in TAILLES],
              ["modèles", "conviennent", "sans index, une transaction", "intersection d'index"])
    differents = [l for l in toutes if l["reponse_identique"] != "oui"]
    A.note(f"Réponses comparées à la lecture sans index : {len(toutes) - len(differents)} cas identiques sur {len(toutes)}.")

    A.sous_titre("b) Coût d'écriture (catalogue de 1 000 modèles)")
    A.tableau([[l["ecriture"], l["commandes"], l["n"], ms(l["mediane_ms"]), ms(l["p95_ms"])] for l in ecrit],
              ["écriture", "commandes", "mesures", "médiane", "95e centile"])
    A.note(f"Index tenus pour {milliers(inventaire['modeles'])} modèles : {inventaire['cles_d_index']} clés, "
           f"{milliers(inventaire['entrees_d_index'])} entrées, soit {A.cellule(inventaire['entrees_par_modele'])} entrées par modèle "
           f"en plus de sa fiche.")
    A.tableau([[milliers(c["modeles"]), ms(c["ecriture_du_catalogue_ms"])] for c in chargements],
              ["modèles", "écriture du catalogue entier (une transaction)"])

    fig, ax = F.figure("Durée d'une recherche selon la taille du catalogue",
                       "Besoin A (dix modèles actifs les moins chers d'une tâche) ; médiane en ms, échelles log.",
                       hauteur=3.8, marges=(0.09, 0.14, 0.60, 0.64), log_x=True, log_y=True)
    F.courbes(ax, list(TAILLES), {f: [next(x["mediane_ms"] for x in toutes if (x["modeles"], x["besoin"], x["facon"]) == (n, "A", f))
                                      for n in TAILLES] for f in facons_a})
    ax.set_xlabel("nombre de modèles au catalogue", fontsize=8.5)
    ax.set_xticks(list(TAILLES))
    F.axes_francais(ax)
    figure_1 = F.enregistrer(fig, "e3_recherche_selon_taille")

    fig, ax = F.figure("Mettre à jour un modèle : la fiche seule, ou la fiche et ses index",
                       "Durée médiane de 200 mises à jour (ms) ; le trait fin va jusqu'au 95e centile",
                       hauteur=2.3, marges=(0.05, 0.17, 0.90, 0.50))
    F.barres_horizontales(ax, [l["ecriture"] for l in ecrit], [l["mediane_ms"] for l in ecrit],
                          [f"{ms(l['mediane_ms'])} · {l['commandes']} commande{'s' if l['commandes'] > 1 else ''}" for l in ecrit],
                          reperes=[l["p95_ms"] for l in ecrit], maximum=max(l["p95_ms"] for l in ecrit) * 1.45)
    F.axes_francais(ax, y=False)
    figure_2 = F.enregistrer(fig, "e3_cout_d_ecriture")

    return {"tables": {"e3_recherches": ecrire_csv("e3_recherches", toutes), "e3_ecritures": ecrire_csv("e3_ecritures", ecrit),
                       "e3_chargements": ecrire_csv("e3_chargements", chargements)},
            "figures": [figure_1, figure_2], "recherches": toutes, "ecritures": ecrit, "inventaire": inventaire}
