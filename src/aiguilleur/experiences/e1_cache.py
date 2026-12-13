"""Expérience 1 — Ce que le cache Redis apporte, devant Cassandra et devant les fournisseurs.

Question. La passerelle lit le profil d'une clé d'API à chaque appel, et resserre les réponses déjà
connues. Que gagne-t-on à passer par Redis, et de quoi ce gain dépend-il ?

Protocole.
  a) Lectures de référence : le profil d'une clé et la fiche d'un modèle sont lus 200 fois par
     chacun des chemins possibles (Redis ; Cassandra ; échec du cache puis remplissage), après 20
     lectures d'échauffement. Pour le chemin « échec », le profil est supprimé avant chaque mesure,
     hors chronomètre.
  b) Cache de réponses : 300 appels passent par la passerelle complète ; une part réglable d'entre
     eux répète l'une de dix questions fréquentes, les autres sont uniques. On relève le nombre
     d'appels servis par le cache, le coût facturé, et le temps passé dans la passerelle et les bases.

Limites. Les deux bases et le client tournent sur la même machine : le temps réseau est celui de
l'interface locale. Les durées et les coûts des modèles sont simulés ; seul le temps passé dans la
passerelle et les bases est mesuré.
"""

from __future__ import annotations

import random
import statistics
import time

from .. import affichage as A
from ..cassandra_db import catalogue as catalogue_c
from ..connexions import Contexte
from ..domaine import Demande
from ..empreintes import empreinte_cle
from ..redis_db import catalogue as catalogue_r
from ..redis_db import controle
from ..services import consultation
from ..services.passerelle import Passerelle
from . import figures as F
from .banc import application_d_essai
from .mesures import chronometrer, ecrire_csv, ms, resume

TITRE = "Apport du cache"
PARTS_REPETEES = (0, 25, 50, 75, 90)
APPELS = 300


def lectures(ctx: Contexte, repetitions: int = 200) -> list[dict]:
    cle = application_d_essai(ctx)
    empreinte = empreinte_cle(cle)
    consultation.profil_de_la_cle(ctx, empreinte)

    def echec_du_cache() -> list[float]:
        durees = []
        for _ in range(repetitions + 20):
            controle.oublier_profil(ctx.r, ctx.cles, empreinte)          # hors chronomètre
            debut = time.perf_counter()
            consultation.profil_de_la_cle(ctx, empreinte)
            durees.append((time.perf_counter() - debut) * 1000)
        return durees[20:]

    mesures = [
        ("profil d'une clé", "Redis (profil en cache)", "HGETALL",
         chronometrer(lambda: controle.lire_profil(ctx.r, ctx.cles, empreinte), repetitions, 20)),
        ("profil d'une clé", "Cassandra (clé, puis application)", "2 SELECT par clé primaire",
         chronometrer(lambda: consultation.profil_de_reference(ctx, empreinte), repetitions, 20)),
        ("profil d'une clé", "Échec du cache : Redis, Cassandra, mise en cache", "HGETALL, 2 SELECT, MULTI…EXEC",
         echec_du_cache()),
        ("fiche d'un modèle", "Redis (fiche)", "HGETALL",
         chronometrer(lambda: catalogue_r.lire_modele(ctx.r, ctx.cles, "aquilon-moyen"), repetitions, 20)),
        ("fiche d'un modèle", "Cassandra (table modeles)", "1 SELECT par clé primaire",
         chronometrer(lambda: catalogue_c.lire_modele(ctx.db, "aquilon-moyen"), repetitions, 20)),
    ]
    return [{"donnee": donnee, "chemin": chemin, "operations": operations, **resume(durees)}
            for donnee, chemin, operations, durees in mesures]


def cache_de_reponses(ctx: Contexte) -> list[dict]:
    passerelle = Passerelle(ctx)
    lignes = []
    for part in PARTS_REPETEES:
        cle = application_d_essai(ctx)
        tirage = random.Random(1000 + part)
        frequentes = [f"Question fréquente n° {i} (série {part} %)" for i in range(10)]
        reponses = []
        for i in range(APPELS):
            prompt = tirage.choice(frequentes) if tirage.random() < part / 100 else f"Question unique n° {i} (série {part} %)"
            reponses.append(passerelle.traiter(Demande(cle, prompt, modele="aquilon-moyen", temperature=0.0,
                                                       sortie_max=200, tokens_contexte=800)))
        servis = [x for x in reponses if x.verdict == "servi"]
        caches = [x for x in reponses if x.verdict == "cache"]
        assert len(servis) + len(caches) == APPELS, {x.motif for x in reponses if not x.accepte}
        lignes.append({
            "part_repetee_pct": part, "appels": APPELS, "servis_par_un_fournisseur": len(servis),
            "servis_par_le_cache": len(caches), "taux_de_cache_pct": round(100 * len(caches) / APPELS, 1),
            "cout_facture_eur": float(sum(x.cout for x in reponses)),
            "duree_simulee_des_modeles_s": round(sum(x.latence_ms for x in servis) / 1000, 1),
            "passerelle_ms_mediane_fournisseur": round(statistics.median(x.passerelle_ms for x in servis), 3),
            "passerelle_ms_mediane_cache": round(statistics.median(x.passerelle_ms for x in caches), 3) if caches else None,
        })
    return lignes


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 1. {TITRE}")
    A.sous_titre("a) Lire une donnée de référence : Redis, Cassandra, ou échec du cache")
    lues = lectures(ctx)
    for donnee in ("profil d'une clé", "fiche d'un modèle"):
        A.note(f"{donnee.capitalize()} :")
        A.tableau([[l["chemin"], l["operations"], l["n"], ms(l["mediane_ms"]), ms(l["p95_ms"])]
                   for l in lues if l["donnee"] == donnee],
                  ["chemin", "opérations", "mesures", "médiane", "95e centile"], largeurs_max={"chemin": 34})
    profil = [l for l in lues if l["donnee"] == "profil d'une clé"]
    gain = profil[1]["mediane_ms"] / profil[0]["mediane_ms"]
    A.note(f"Le profil lu dans Redis coûte {F.fr(gain, 1)} fois moins que dans Cassandra (médianes). Un échec du cache "
           f"coûte plus cher qu'une lecture directe de Cassandra : il paie les deux lectures et l'écriture du cache.")

    A.sous_titre(f"b) Cache de réponses : {APPELS} appels, part variable de questions répétées")
    reponses = cache_de_reponses(ctx)
    A.tableau([[f"{l['part_repetee_pct']} %", l["servis_par_un_fournisseur"], l["servis_par_le_cache"],
                f"{A.cellule(l['taux_de_cache_pct'])} %", f"{l['cout_facture_eur']:.6f} €".replace(".", ","),
                f"{A.cellule(l['duree_simulee_des_modeles_s'])} s", ms(l["passerelle_ms_mediane_fournisseur"]),
                ms(l["passerelle_ms_mediane_cache"]) if l["passerelle_ms_mediane_cache"] else "—"] for l in reponses],
              ["répétées", "fournisseur", "cache", "taux", "coût facturé", "durée simulée", "temps (servi)", "temps (cache)"])
    A.note("répétées : part des appels qui reprennent l'une des dix questions fréquentes · fournisseur, cache : appels "
           "servis par l'un et par l'autre · taux : part servie par le cache · durée simulée : temps que les modèles "
           "auraient mis à répondre · temps : médiane du temps passé dans la passerelle et les deux bases, pour un "
           "appel servi par un fournisseur, puis par le cache.")
    A.note("Les dix questions fréquentes doivent chacune être posée une première fois : le taux de cache reste un "
           "peu en dessous de la part de questions répétées.")

    fig, ax = F.figure("Lecture du profil d'une clé d'API, selon le chemin suivi",
                       f"Durée médiane de {profil[0]['n']} lectures (ms) ; le trait fin va jusqu'au 95e centile",
                       hauteur=2.9, marges=(0.05, 0.13, 0.90, 0.60))
    F.barres_horizontales(ax, [l["chemin"] for l in profil], [l["mediane_ms"] for l in profil],
                          [ms(l["mediane_ms"]) for l in profil], reperes=[l["p95_ms"] for l in profil])
    F.axes_francais(ax, y=False)
    figure_1 = F.enregistrer(fig, "e1_lecture_du_profil")

    fig, ax = F.figure(f"Coût facturé pour {APPELS} appels, selon la part de questions répétées",
                       "Coût total en euros (tarifs simulés) ; une question répétée est servie par le cache, sans frais",
                       marges=(0.09, 0.16, 0.84, 0.62))
    x, y = [l["part_repetee_pct"] for l in reponses], [l["cout_facture_eur"] for l in reponses]
    F.courbes(ax, x, {"coût facturé": y})
    ax.set_ylim(0, max(y) * 1.15)
    ax.set_xlabel("part de questions répétées (%)", fontsize=8.5)
    for i in (0, len(x) - 1):
        ax.annotate(f"{y[i]:.3f} €".replace(".", ","), (x[i], y[i]), xytext=(0, 8), textcoords="offset points",
                    ha="center", fontsize=8.5, color=F.ENCRE)
    F.axes_francais(ax)
    figure_2 = F.enregistrer(fig, "e1_cout_selon_repetitions")

    return {"tables": {"e1_lectures": ecrire_csv("e1_lectures", lues), "e1_cache_de_reponses": ecrire_csv("e1_cache_de_reponses", reponses)},
            "figures": [figure_1, figure_2], "lectures": lues, "reponses": reponses}
