"""Expérience 2 — Expiration : fenêtres de quota, peuplement des clés, précision des échéances.

Questions.
  a) Le quota par fenêtre fixe (un compteur par minute d'horloge) laisse-t-il vraiment passer plus
     d'appels que prévu autour d'un changement de fenêtre ? Que coûte la fenêtre glissante ?
  b) Une durée de vie borne-t-elle le nombre de clés présentes sous un flux constant d'écritures ?
  c) Avec quelle précision une donnée expire-t-elle, dans Redis et dans Cassandra ?

Protocole.
  a) Quota de 20 appels par fenêtre de 2 s. Vingt appels sont envoyés dans les 0,3 s qui précèdent un
     changement de fenêtre, vingt autres juste après. Chaque appel est présenté aux deux stratégies
     (clés distinctes). Cinq répétitions. On compte les appels acceptés et le plus grand nombre
     d'appels acceptés sur un intervalle quelconque de 2 s.
  b) Trois écrivains ajoutent 25 clés par seconde pendant 8 s : sans durée de vie, avec 4 s, avec 2 s.
     Le nombre de clés présentes est relevé toutes les 0,25 s (EXISTS sur les clés écrites),
     jusqu'à 5 s après la fin des écritures.
  c) Redis : SET … EX de 1, 2 et 3 s, trente essais chacun, présence relevée toutes les 2 ms.
     Cassandra : INSERT … USING TTL de 2 et 3 s, trente essais chacun, écrits à des instants
     quelconques de la seconde, présence relevée toutes les 20 ms.

Limites. Les instants sont mesurés côté client : ils incluent l'aller-retour (moins d'une
milliseconde ici) et le pas de relevé. L'essai (a) dépend de l'horloge : les rafales sont calées
sur le changement de fenêtre, cas le plus défavorable à la fenêtre fixe.
"""

from __future__ import annotations

import random
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from .. import affichage as A
from ..cassandra_db import journal
from ..connexions import Contexte
from ..domaine import Appel, nouvel_identifiant
from ..redis_db import controle, entretien
from ..redis_db.cles import Cles
from . import figures as F
from .mesures import chronometrer, ecrire_csv, ms, resume

TITRE = "Expiration"
QUOTA, FENETRE = 20, 2


def _plus_grand_nombre_sur_un_intervalle(instants: list[float], duree: float) -> int:
    """Le plus grand nombre d'événements contenus dans un intervalle glissant de `duree` secondes."""
    instants = sorted(instants)
    meilleur = debut = 0
    for fin in range(len(instants)):
        while instants[fin] - instants[debut] >= duree:
            debut += 1
        meilleur = max(meilleur, fin - debut + 1)
    return meilleur


def fenetres(ctx: Contexte, repetitions: int = 5) -> tuple[list[dict], dict]:
    r, cles = ctx.r, Cles(f"{ctx.cles.p}:e2")
    lignes, premiere = [], {}
    for numero in range(1, repetitions + 1):
        cle_fixe, cle_glissante = f"fixe-{uuid.uuid4().hex[:8]}", f"glissante-{uuid.uuid4().hex[:8]}"
        frontiere = (int(time.time() // FENETRE) + 2) * FENETRE                 # un changement de fenêtre à venir
        acceptes: dict[str, list[float]] = {"fenêtre fixe": [], "fenêtre glissante": []}
        par_rafale = {"fenêtre fixe": [0, 0], "fenêtre glissante": [0, 0]}
        for rafale, depart in enumerate((frontiere - 0.30, frontiere + 0.02)):
            time.sleep(max(0.0, depart - time.time()))
            for _ in range(QUOTA):
                instant = time.time()
                if controle.compter_appel(r, cles, cle_fixe, QUOTA, FENETRE, instant)[0]:
                    acceptes["fenêtre fixe"].append(instant - frontiere)
                    par_rafale["fenêtre fixe"][rafale] += 1
                if controle.compter_appel_glissant(r, cles, cle_glissante, QUOTA, FENETRE, instant)[0]:
                    acceptes["fenêtre glissante"].append(instant - frontiere)
                    par_rafale["fenêtre glissante"][rafale] += 1
                time.sleep(0.011)
        for strategie, instants in acceptes.items():
            lignes.append({"repetition": numero, "strategie": strategie, "quota": QUOTA, "fenetre_s": FENETRE,
                           "acceptes_avant_le_changement": par_rafale[strategie][0],
                           "acceptes_apres_le_changement": par_rafale[strategie][1],
                           "acceptes_au_total": len(instants),
                           "maximum_sur_un_intervalle_de_la_duree_de_la_fenetre": _plus_grand_nombre_sur_un_intervalle(instants, FENETRE)})
        if numero == 1:
            premiere = acceptes
    return lignes, premiere


def cout_d_un_controle(ctx: Contexte) -> list[dict]:
    r, cles = ctx.r, Cles(f"{ctx.cles.p}:e2")
    fixe = chronometrer(lambda: controle.compter_appel(r, cles, "cout-fixe", 10**9, 60), 300, 20)
    glissante = chronometrer(lambda: controle.compter_appel_glissant(r, cles, "cout-glissant", 10**9, 60), 300, 20)
    return [
        {"strategie": "fenêtre fixe", "commandes": "MULTI ; INCR ; EXPIRE ; EXEC", **resume(fixe),
         "ce_que_redis_garde_apres_320_appels": "1 entier (STRING)"},
        {"strategie": "fenêtre glissante", "commandes": "MULTI ; ZREMRANGEBYSCORE ; ZADD ; ZCARD ; EXPIRE ; EXEC", **resume(glissante),
         "ce_que_redis_garde_apres_320_appels": f"{r.zcard(cles.quota_glissant('cout-glissant'))} membres (ZSET)"},
    ]


def peuplement(ctx: Contexte, debit: int = 25, duree: float = 8.0, suite: float = 5.0) -> list[dict]:
    r, prefixe = ctx.r, f"{ctx.cles.p}:e2:pop"
    variantes = {"sans durée de vie": None, "durée de vie de 4 s": 4, "durée de vie de 2 s": 2}
    ecrites: dict[str, list[str]] = {nom: [] for nom in variantes}
    fini = threading.Event()
    depart = time.time() + 0.2

    def ecrire(nom: str, ttl: int | None) -> None:
        for i in range(int(debit * duree)):
            time.sleep(max(0.0, depart + i / debit - time.time()))
            cle = f"{prefixe}:{ttl or 0}:{i}"
            r.set(cle, "x", ex=ttl)
            ecrites[nom].append(cle)

    def relever() -> list[dict]:
        releves = []
        while not fini.is_set():
            t = time.time() - depart
            if t >= 0:
                for nom in variantes:
                    cles_ecrites = list(ecrites[nom])
                    releves.append({"seconde": round(t, 2), "variante": nom,
                                    "cles_presentes": r.exists(*cles_ecrites) if cles_ecrites else 0})
            time.sleep(0.25)
        return releves

    with ThreadPoolExecutor(max_workers=4) as groupe:
        releveur = groupe.submit(relever)
        ecrivains = [groupe.submit(ecrire, nom, ttl) for nom, ttl in variantes.items()]
        for e in ecrivains:
            e.result()
        time.sleep(suite)
        fini.set()
        return releveur.result()


def precision(ctx: Contexte, essais: int = 10, lots: int = 3) -> list[dict]:
    r, db, prefixe = ctx.r, ctx.db, f"{ctx.cles.p}:e2:ttl"
    tirage = random.Random(11)

    def redis_(ttl: int, i: int) -> float:
        time.sleep(tirage.random())
        cle = f"{prefixe}:{ttl}:{i}"
        debut = time.perf_counter()
        r.set(cle, "x", ex=ttl)
        time.sleep(ttl - 0.15)
        while r.exists(cle):
            time.sleep(0.002)
        return (time.perf_counter() - debut) * 1000

    def cassandra(ttl: int, i: int) -> float:
        time.sleep(tirage.random())                      # écriture à un instant quelconque de la seconde
        appel = Appel(nouvel_identifiant(), "banc-ttl", "banc", "en_cours", modele_demande="aquilon-moyen",
                      cout_estime=Decimal("0.001"))
        debut = time.perf_counter()
        journal.ouvrir_appel(db, appel, ttl)
        time.sleep(max(0.0, ttl - 1.3))
        while journal.lire_appel(db, appel.appel_id) is not None:
            time.sleep(0.02)
        return (time.perf_counter() - debut) * 1000

    delais: dict[tuple, list[float]] = {}
    for lot in range(lots):                        # dix essais par durée à la fois : les relevés ne se gênent pas
        with ThreadPoolExecutor(max_workers=5 * essais) as groupe:
            futurs = {("Redis", "SET … EX", ttl): [groupe.submit(redis_, ttl, lot * essais + i) for i in range(essais)]
                      for ttl in (1, 2, 3)}
            futurs |= {("Cassandra", "INSERT … USING TTL", ttl): [groupe.submit(cassandra, ttl, i) for i in range(essais)]
                       for ttl in (2, 3)}
            for cas, attendus in futurs.items():
                delais.setdefault(cas, []).extend(f.result() for f in attendus)
    return [{"base": base, "commande": commande, "duree_de_vie_demandee_s": ttl, "essais": len(d),
             "disparition_min_ms": round(min(d), 1), "disparition_mediane_ms": round(statistics.median(d), 1),
             "disparition_max_ms": round(max(d), 1)} for (base, commande, ttl), d in delais.items()]


def executer(ctx: Contexte) -> dict:
    A.titre(f"Expérience 2. {TITRE}")
    cles = Cles(f"{ctx.cles.p}:e2")

    A.sous_titre(f"a) Quota de {QUOTA} appels par fenêtre de {FENETRE} s : deux rafales autour d'un changement de fenêtre")
    lignes_fenetres, premiere = fenetres(ctx)
    bilan = []
    for strategie in ("fenêtre fixe", "fenêtre glissante"):
        choisies = [l for l in lignes_fenetres if l["strategie"] == strategie]
        maxima = sorted({l["maximum_sur_un_intervalle_de_la_duree_de_la_fenetre"] for l in choisies})
        bilan.append([strategie, len(choisies), sorted({l["acceptes_avant_le_changement"] for l in choisies}),
                      sorted({l["acceptes_apres_le_changement"] for l in choisies}), maxima,
                      "respecté" if max(maxima) <= QUOTA else "dépassé"])
    A.tableau(bilan, ["stratégie", "essais", "avant", "après", f"maximum sur {FENETRE} s", f"quota de {QUOTA}"])
    A.note(f"avant, après : appels acceptés avant et après le changement de fenêtre (20 envoyés chaque fois) · "
           f"maximum sur {FENETRE} s : plus grand nombre d'appels acceptés sur un intervalle quelconque de {FENETRE} s.")
    couts = cout_d_un_controle(ctx)
    A.tableau([[l["strategie"], l["commandes"], ms(l["mediane_ms"]), ms(l["p95_ms"]), l["ce_que_redis_garde_apres_320_appels"]]
               for l in couts], ["stratégie", "commandes d'un contrôle", "médiane", "95e centile", "gardé (320 appels)"],
              largeurs_max={"commandes d'un contrôle": 34})

    A.sous_titre("b) Clés présentes sous un flux de 25 écritures par seconde pendant 8 s")
    releves = peuplement(ctx)
    paliers = []
    for nom in ("sans durée de vie", "durée de vie de 4 s", "durée de vie de 2 s"):
        serie = [l for l in releves if l["variante"] == nom]
        regime = [l["cles_presentes"] for l in serie if 5 <= l["seconde"] <= 8]
        paliers.append([nom, max(l["cles_presentes"] for l in serie), round(statistics.median(regime)),
                        serie[-1]["cles_presentes"]])
    A.tableau(paliers, ["variante", "maximum relevé", "médiane entre 5 et 8 s", "5 s après la fin des écritures"])

    A.sous_titre("c) Précision de l'expiration")
    delais = precision(ctx)
    A.tableau([[l["base"], l["commande"], f"{l['duree_de_vie_demandee_s']} s", l["essais"], f"{l['disparition_min_ms']:.0f} ms",
                f"{l['disparition_mediane_ms']:.0f} ms", f"{l['disparition_max_ms']:.0f} ms"] for l in delais],
              ["base", "commande", "durée demandée", "essais", "disparition : min", "médiane", "max"])
    A.note("Redis expire à la milliseconde près. Cassandra compte en secondes entières : la donnée disparaît au "
           "changement de seconde, donc jusqu'à une seconde avant la durée demandée.")

    fig, ax = F.figure("Appels acceptés autour d'un changement de fenêtre de quota",
                       f"Cumul des appels acceptés ; {QUOTA} appels envoyés juste avant le changement, {QUOTA} juste après",
                       marges=(0.08, 0.16, 0.70, 0.60))
    x, y = {}, {}
    for nom, instants in premiere.items():
        x[nom] = [-0.36] + instants + [0.36]
        y[nom] = [0] + list(range(1, len(instants) + 1)) + [len(instants)]
    F.courbes(ax, x, y, marqueurs=False, escalier=True)
    F.repere_horizontal(ax, QUOTA, f"quota : {QUOTA} appels par fenêtre de {FENETRE} s")
    ax.annotate("avant le changement, les deux\ncourbes sont confondues", (-0.13, 9), xytext=(10, -4),
                textcoords="offset points", ha="left", va="top", fontsize=8, color=F.ENCRE_2)
    ax.axvline(0, color=F.AXE, linewidth=0.8, zorder=1)
    ax.annotate("changement de fenêtre", (0, 1.0), xycoords=("data", "axes fraction"), xytext=(4, -2),
                textcoords="offset points", ha="left", va="top", fontsize=8, color=F.ENCRE_2)
    ax.set_xlim(-0.36, 0.36)
    ax.set_ylim(0, 2 * QUOTA + 4)
    ax.set_xlabel("secondes écoulées depuis le changement de fenêtre", fontsize=8.5)
    F.axes_francais(ax)
    figure_1 = F.enregistrer(fig, "e2_fenetre_fixe_ou_glissante")

    fig, ax = F.figure("Clés présentes dans Redis sous un flux constant d'écritures",
                       "25 écritures par seconde pendant 8 s, puis plus rien ; relevé toutes les 0,25 s",
                       marges=(0.08, 0.16, 0.87, 0.56))
    noms = ["sans durée de vie", "durée de vie de 4 s", "durée de vie de 2 s"]
    F.courbes(ax, {n: [l["seconde"] for l in releves if l["variante"] == n] for n in noms},
              {n: [l["cles_presentes"] for l in releves if l["variante"] == n] for n in noms}, marqueurs=False,
              etiquettes_de_fin=False)
    ax.axvline(8, color=F.AXE, linewidth=0.8, zorder=1)
    ax.annotate("fin des écritures", (8, 1.0), xycoords=("data", "axes fraction"), xytext=(4, -2),
                textcoords="offset points", ha="left", va="top", fontsize=8, color=F.ENCRE_2)
    ax.set_ylim(0, 245)
    ax.set_xlabel("secondes écoulées", fontsize=8.5)
    F.axes_francais(ax)
    figure_2 = F.enregistrer(fig, "e2_cles_presentes")

    entretien.vider(ctx.r, cles)
    return {"tables": {"e2_fenetres": ecrire_csv("e2_fenetres", lignes_fenetres), "e2_cout_du_controle": ecrire_csv("e2_cout_du_controle", couts),
                       "e2_cles_presentes": ecrire_csv("e2_cles_presentes", releves), "e2_precision": ecrire_csv("e2_precision", delais)},
            "figures": [figure_1, figure_2], "fenetres": lignes_fenetres, "couts": couts, "precision": delais}
