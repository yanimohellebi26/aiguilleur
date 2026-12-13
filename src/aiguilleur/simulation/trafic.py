"""Trafic en direct : des demandes semblables à celles du jeu de données, envoyées à la passerelle.

Sert à animer l'interface de démonstration et à mesurer la passerelle sous charge. Les demandes
sont tirées des mêmes gabarits que l'historique ; une graine fixe redonne les mêmes demandes.
"""

from __future__ import annotations

import random
import statistics
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from ..connexions import Contexte
from ..domaine import Demande, Reponse
from ..services.passerelle import Passerelle
from .fournisseurs import FournisseursSimules
from .generateur import ACTEURS, APPLICATIONS, Generateur, cle_de_demonstration


def tirer_des_taches(n: int, graine: int | None = None) -> list[dict]:
    """n tâches : un appel isolé, ou une courte session pour les applications d'agents."""
    g = Generateur("petit", graine=graine if graine is not None else random.randrange(1 << 30))
    t, taches, appels = g.tirage, [], 0
    poids = [a["par_jour"] for a in APPLICATIONS]
    while appels < n:
        application = t.choices(APPLICATIONS, weights=poids)[0]
        base = {"cle": cle_de_demonstration(application["app_id"]), "tache": application["tache"],
                "temperature": application["temperature"], "sortie_max": application["sortie_max"]}
        if "sessions" not in application:
            prompt, contexte = g.prompt_pour(application)
            modele = t.choices(application["modeles"], weights=[0.62, 0.25, 0.09, 0.04][:len(application["modeles"])])[0]
            taches.append({"app_id": application["app_id"], "demandes": [Demande(prompt=prompt, modele=modele, tokens_contexte=contexte, **base)]})
            appels += 1
            continue
        etapes = min(n - appels, t.randint(3, 6))
        demandes = []
        for etape in range(1, etapes + 1):
            prompt, contexte = g.prompt_pour(application)
            demandes.append(Demande(prompt=f"Étape {etape} — {prompt}", modele=t.choice(application["modeles"]),
                                    tokens_contexte=contexte + 200 * etape, acteur=ACTEURS[(etape - 1) % 3], **base))
        taches.append({"app_id": application["app_id"], "session": f"{application['nom']} — essai en direct",
                       "demandes": demandes})
        appels += etapes
    return taches


def lancer(ctx: Contexte, appels: int = 200, fils: int = 4, graine: int | None = None,
           attendre: bool = False, acceleration: float = 20.0) -> dict:
    """Envoie `appels` demandes à la passerelle depuis `fils` clients simultanés. Renvoie un bilan."""
    passerelle = Passerelle(ctx, FournisseursSimules(ctx, attendre=attendre, acceleration=acceleration))
    taches = tirer_des_taches(appels, graine)

    def executer(tache: dict) -> list[Reponse]:
        demandes = tache["demandes"]
        if "session" in tache:
            session_id = passerelle.ouvrir_session(demandes[0].cle, tache["session"])
            for d in demandes:
                d.session_id = session_id
        return [passerelle.traiter(d) for d in demandes]

    debut = time.perf_counter()
    with ThreadPoolExecutor(max_workers=fils) as groupe:
        reponses = [rep for lot in groupe.map(executer, taches) for rep in lot]
    duree = time.perf_counter() - debut
    temps = sorted(rep.passerelle_ms for rep in reponses)
    return {
        "appels": len(reponses), "fils": fils, "secondes": round(duree, 2),
        "appels_par_seconde": round(len(reponses) / duree, 1),
        "verdicts": dict(Counter(rep.verdict for rep in reponses)),
        "motifs": dict(Counter(rep.motif for rep in reponses if rep.verdict == "refuse")),
        "cout": sum(rep.cout for rep in reponses),
        "passerelle_ms_mediane": round(statistics.median(temps), 2),
        "passerelle_ms_p95": round(temps[int(0.95 * (len(temps) - 1))], 2),
        "passerelle_ms_max": round(temps[-1], 2),
    }
