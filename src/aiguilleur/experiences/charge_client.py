"""Client des essais de charge : un processus, une connexion HTTP gardée ouverte, des requêtes en boucle.

Ce module n'importe que la bibliothèque standard : chaque client est un processus lancé par
`multiprocessing` (méthode spawn), et il doit démarrer vite.
"""

from __future__ import annotations

import http.client
import json
import random
import time

N_QUESTIONS = 500          # charge « mixte » : questions tirées selon une loi de Zipf (exposant 1,1)
PART_DETERMINISTE = 0.7    # charge « mixte » : part des requêtes à température 0 (seules réutilisables)
SORTIE_MAX = 64


def _poids_zipf(n: int, exposant: float = 1.1) -> list[float]:
    return [1 / (k ** exposant) for k in range(1, n + 1)]


def requete(charge: str, tirage: random.Random, serie: str, numero: int, rang: int, poids: list[float]) -> dict:
    if charge == "miss":                 # chaque question est nouvelle : rien n'est réutilisable
        question, temperature = f"[{serie}] question {numero}-{rang} : comment exporter mes factures ?", 0.7
    elif charge == "hit":                # toujours la même question à température 0 : tout vient du cache
        question, temperature = f"[{serie}] comment exporter mes factures ?", 0.0
    else:                                # quelques questions très fréquentes, beaucoup de rares
        k = tirage.choices(range(N_QUESTIONS), poids)[0]
        question = f"[{serie}] question fréquente n° {k} : comment exporter mes factures ?"
        temperature = 0.0 if tirage.random() < PART_DETERMINISTE else 0.7
    return {"model": "aquilon-moyen", "messages": [{"role": "user", "content": question}],
            "temperature": temperature, "max_tokens": SORTIE_MAX}


def client(port: int, cle: str, charge: str, serie: str, numero: int, depart: float, fin: float,
           echauffement: float, graine: int) -> list[tuple[float, float, str, int]]:
    """Envoie des requêtes de `depart` à `fin` (heure murale). Renvoie, pour chaque requête partie après
    l'échauffement : (durée vue par le client en ms, durée dans la passerelle en ms, verdict, statut HTTP)."""
    tirage = random.Random(graine)
    poids = _poids_zipf(N_QUESTIONS)
    entetes = {"Authorization": f"Bearer {cle}", "Content-Type": "application/json"}
    connexion = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    mesures = []
    rang = 0
    while time.time() < depart:
        time.sleep(0.001)
    debut_des_mesures = depart + echauffement
    while True:
        instant = time.time()
        if instant >= fin:
            break
        corps = json.dumps(requete(charge, tirage, serie, numero, rang, poids)).encode()
        rang += 1
        t0 = time.perf_counter()
        try:
            connexion.request("POST", "/v1/chat/completions", corps, entetes)
            reponse = connexion.getresponse()
            donnees = reponse.read()
            statut = reponse.status
        except (OSError, http.client.HTTPException):
            connexion.close()
            connexion = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            if instant >= debut_des_mesures:
                mesures.append(((time.perf_counter() - t0) * 1000, float("nan"), "echec_http", 0))
            continue
        duree = (time.perf_counter() - t0) * 1000
        if instant < debut_des_mesures:
            continue
        try:
            infos = json.loads(donnees).get("aiguilleur") or {}
        except ValueError:
            infos = {}
        mesures.append((duree, float(infos.get("passerelle_ms", "nan")), infos.get("verdict", f"http_{statut}"), statut))
    connexion.close()
    return mesures


def client_depuis_tuple(arguments: tuple) -> list:
    return client(*arguments)
