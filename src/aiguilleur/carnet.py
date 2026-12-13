"""Outils des notebooks : montrer une requête, la fonction qui l'exécute, ce qui part réellement vers chaque base.

    requetes_cassandra(db)   note les requêtes CQL exécutées dans le bloc, avec leurs paramètres
    commandes_redis(r)       note les commandes Redis reçues par le serveur pendant le bloc
    Dialogue(r, nom)         une connexion Redis tenue à la main : commande, réponse brute du serveur
    source(fonction)         affiche le code Python d'une fonction du projet
    lignes(resultat)         affiche des lignes Cassandra sous forme de tableau

`commandes_redis` s'appuie sur MONITOR, commande de diagnostic qui retransmet tout ce que le serveur
reçoit. C'est un instrument d'observation : aucune fonctionnalité du projet ne l'utilise.
"""

from __future__ import annotations

import inspect
import re
import statistics
import textwrap
import threading
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal

from . import affichage as A
from .connexions import Cassandra


def _abreger(texte: str) -> str:
    """Raccourcit les empreintes SHA-256 (64 chiffres hexadécimaux) : `f4b0d0b12244…`."""
    return re.sub(r"\b([0-9a-f]{12})[0-9a-f]{52}\b", r"\1…", texte)


def _valeur(v) -> str:
    if isinstance(v, str):
        return "'" + (v if len(v) <= 28 else v[:12] + "…" + v[-6:]) + "'"
    if isinstance(v, (set, frozenset)):
        return "{" + ", ".join(sorted(_valeur(x) for x in v)) + "}"
    if isinstance(v, (list, tuple)) and not hasattr(v, "_fields"):
        return "[" + ", ".join(_valeur(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_valeur(k)}: {_valeur(x)}" for k, x in v.items()) + "}"
    if hasattr(v, "_fields"):
        return "(" + ", ".join(str(x) for x in v) + ")"
    return str(v)


@contextmanager
def requetes_cassandra(db: Cassandra, montrer: bool = True, largeur: int = 100):
    """Note les requêtes CQL exécutées dans le bloc ; les affiche en sortie avec leurs paramètres."""
    db.observees = []
    try:
        yield db.observees
    finally:
        observees, db.observees = db.observees, None
        if montrer:
            for cql, parametres in observees:
                for i, ligne in enumerate(textwrap.wrap(cql, largeur - 8, break_on_hyphens=False)):
                    print(("CQL ›   " if i == 0 else "        ") + ligne)
                if parametres:
                    for i, ligne in enumerate(textwrap.wrap("[" + ", ".join(_valeur(p) for p in parametres) + "]", largeur - 8,
                                                            break_on_hyphens=False)):
                        print(("    ?   " if i == 0 else "        ") + ligne)


@contextmanager
def commandes_redis(r, montrer: bool = True, largeur: int = 100, maximum: int = 40):
    """Note les commandes reçues par le serveur Redis pendant le bloc ; les affiche en sortie."""
    recues: list[str] = []
    marque, pret = uuid.uuid4().hex, threading.Event()

    def ecouter() -> None:
        with r.monitor() as moniteur:
            pret.set()
            for evenement in moniteur.listen():
                if marque in evenement["command"]:
                    return
                if not evenement["command"].startswith("CLIENT SETINFO"):
                    recues.append(evenement["command"])

    fil = threading.Thread(target=ecouter, daemon=True)
    fil.start()
    pret.wait(2)
    time.sleep(0.02)
    try:
        yield recues
    finally:
        r.echo(marque)
        fil.join(2)
        if montrer:
            for commande in recues[:maximum]:
                for i, ligne in enumerate(textwrap.wrap(_abreger(commande), largeur - 10, break_on_hyphens=False)):
                    print(("Redis ›   " if i == 0 else "          ") + ligne)
            if len(recues) > maximum:
                print(f"          … ({len(recues) - maximum} autres commandes)")


class Dialogue:
    """Une connexion Redis tenue à la main, comme dans redis-cli : chaque commande et la réponse brute
    du serveur sont affichées. Sert à montrer ce que répond Redis pendant une transaction
    (OK, QUEUED, puis la liste des résultats d'EXEC, ou « nil » si la transaction est abandonnée).
    """

    def __init__(self, r, nom: str = "client"):
        self._reserve = r.connection_pool
        self._connexion = self._reserve.get_connection()
        self.nom = nom

    def __call__(self, *commande):
        self._connexion.send_command(*commande)
        try:
            reponse = self._connexion.read_response()
        except Exception as erreur:                      # erreur renvoyée par le serveur : on l'affiche
            reponse = erreur
        gauche = f"{self.nom} › {' '.join(str(c) for c in commande)}"
        print(f"{gauche:<62} → {_reponse(reponse)}")
        return reponse

    def fermer(self) -> None:
        self._reserve.release(self._connexion)


def _reponse(reponse) -> str:
    if reponse is None:
        return "(nil)"
    if isinstance(reponse, Exception):
        return f"(erreur) {str(reponse)[:70]}"
    if isinstance(reponse, (list, tuple)):
        return "[" + ", ".join(_reponse(x) for x in reponse) + "]"
    if isinstance(reponse, bytes):
        return reponse.decode()
    return str(reponse)


def source(*fonctions) -> None:
    """Affiche le code Python d'une ou plusieurs fonctions du projet."""
    for fonction in fonctions:
        print(textwrap.dedent(inspect.getsource(fonction)).rstrip())
        print()


def cql(*requetes: str, largeur: int = 100) -> None:
    """Affiche une requête CQL telle qu'elle est écrite dans le code (mise sur plusieurs lignes si elle est longue)."""
    for requete in requetes:
        for ligne in textwrap.wrap(" ".join(requete.split()), largeur, break_on_hyphens=False, subsequent_indent="    "):
            print(ligne)
        print()


def lignes(resultat, colonnes: list[str] | None = None, n: int = 10, largeurs_max: dict | None = None) -> None:
    """Affiche des lignes Cassandra (tuples nommés) en tableau ; au plus `n` lignes."""
    resultat = list(resultat)
    if not resultat:
        print("  (aucune ligne)")
        return
    colonnes = colonnes or list(resultat[0]._fields)
    A.tableau([[_cellule(getattr(l, c)) for c in colonnes] for l in resultat[:n]], colonnes, largeurs_max=largeurs_max)
    if len(resultat) > n:
        print(f"  … {len(resultat)} lignes au total, {n} affichées")


def _cellule(v):
    if type(v).__name__ == "SortedSet":                  # type du pilote pour une colonne set<…>
        return set(v)
    if type(v).__name__ == "OrderedMapSerializedKey":    # type du pilote pour une colonne map<…>
        return dict(v)
    if isinstance(v, uuid.UUID):
        return str(v)[:8] + "…"
    if hasattr(v, "_fields"):                            # type défini par l'utilisateur
        return " / ".join(str(x) for x in v)
    if isinstance(v, Decimal):
        return v
    if hasattr(v, "date") and callable(v.date) and not hasattr(v, "hour"):
        return str(v)
    if hasattr(v, "strftime") and hasattr(v, "hour"):
        return v.strftime("%d/%m %H:%M:%S")
    return v


def duree(fonction, repetitions: int = 30, echauffement: int = 3) -> dict:
    """Temps d'exécution d'une fonction, en millisecondes : médiane, 95e centile, extrêmes."""
    for _ in range(echauffement):
        fonction()
    mesures = []
    for _ in range(repetitions):
        debut = time.perf_counter()
        fonction()
        mesures.append((time.perf_counter() - debut) * 1000)
    mesures.sort()
    return {"mediane_ms": round(statistics.median(mesures), 3), "p95_ms": round(mesures[int(0.95 * (len(mesures) - 1))], 3),
            "min_ms": round(mesures[0], 3), "max_ms": round(mesures[-1], 3), "n": repetitions}
