"""Essais de charge de l'API (partie 2, E4) : débit, durée ajoutée par la passerelle, réutilisation.

Questions.
  a) Combien d'appels par seconde l'API sert-elle sur ce poste, avec un et avec quatre processus ?
  b) Quelle durée la passerelle ajoute-t-elle à chaque appel (contrôles, cache, journal, solde),
     au 50e, 95e et 99e centile, et comment cette durée évolue-t-elle quand la charge monte ?
  c) Avec un trafic où certaines questions reviennent souvent, quelle part des appels le cache sert-il ?

Protocole.
  - Banc à part : keyspace `aiguilleur_charge`, base Redis 13, préfixe `charge`, petit jeu de
    données (graine 7). Une équipe au budget large et une application au quota large : aucun refus.
  - Le serveur est `./aiguilleur serveur` (uvicorn), lancé dans un processus à part, avec 1 puis
    4 processus. Les modèles simulés répondent sans attendre : tout le temps mesuré est celui de
    HTTP, de la passerelle et des deux bases.
  - Les clients sont des processus (un par client simultané), chacun avec une connexion gardée
    ouverte et une clé d'API à lui ; ils envoient leurs requêtes en boucle fermée (la suivante part
    quand la réponse est arrivée). 1, 2, 4, 8, 16 et 32 clients.
  - Trois charges : « miss » (questions toutes différentes, température 0,7 : rien n'est
    réutilisable), « hit » (la même question à température 0 : tout vient du cache après le premier
    appel), « mixte » (500 questions tirées selon une loi de Zipf d'exposant 1,1, 70 % à température 0).
    Chaque mesure a son propre jeu de questions : le cache part vide.
  - Chaque mesure dure 10 s (profil complet), dont 2 s d'échauffement écartées.
  - Relevés : appels servis par seconde ; durée vue par le client (aller-retour HTTP complet) ;
    durée dans la passerelle (`passerelle_ms`, renvoyée par l'API, hors attente du fournisseur) ;
    part servie par le cache ; refus et erreurs.

Limites. Clients et serveur partagent la même machine (16 cœurs logiques) : au-delà de 16 clients,
ils se disputent les processeurs, et le débit mesuré est une borne basse. Cassandra et Redis tournent
eux aussi sur ce poste, avec un seul nœud. Ces chiffres valent pour ce poste, pas pour un déploiement.
"""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import platform
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from datetime import datetime, timezone

from .. import affichage as A
from ..config import RACINE
from . import charge_client
from .banc import application_d_essai, fermer_banc, ouvrir_banc
from .mesures import RESULTATS, centile, ecrire_csv, milliers

KEYSPACE, BASE_REDIS, PREFIXE = "aiguilleur_charge", 13, "charge"
PROFILS = {
    "complet": {"clients": (1, 2, 4, 8, 16, 32), "travailleurs": (1, 4), "charges": ("miss", "hit", "mixte"),
                "duree": 10.0, "echauffement": 2.0},
    "rapide": {"clients": (1, 4, 16), "travailleurs": (1,), "charges": ("miss", "hit", "mixte"),
               "duree": 3.0, "echauffement": 1.0},
}
NOMS = {"miss": "sans réutilisation", "hit": "tout en cache", "mixte": "trafic mixte"}


def _port_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Serveur:
    """`./aiguilleur serveur` dans un processus à part, sur le banc de charge."""

    def __init__(self, travailleurs: int):
        self.port, self.travailleurs = _port_libre(), travailleurs
        self.journal = tempfile.NamedTemporaryFile(prefix="aiguilleur_charge_", suffix=".log", delete=False)
        env = {**os.environ, "AIGUILLEUR_KEYSPACE": KEYSPACE, "AIGUILLEUR_REDIS_BASE": str(BASE_REDIS),
               "AIGUILLEUR_REDIS_PREFIXE": PREFIXE, "AIGUILLEUR_CONNECTEURS": "aucun",
               "PYTHONPATH": str(RACINE / "src")}
        self.processus = subprocess.Popen(
            [sys.executable, "-m", "aiguilleur", "serveur", "--port", str(self.port), "--travailleurs", str(travailleurs),
             "--journal", "warning", "--sans-acces"], cwd=RACINE, env=env, stdout=self.journal, stderr=subprocess.STDOUT,
            start_new_session=True)
        for _ in range(300):
            if self.processus.poll() is not None:
                raise RuntimeError(f"le serveur s'est arrêté au démarrage (voir {self.journal.name})")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/sante", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            self.arreter()
            raise RuntimeError("le serveur ne répond pas")
        time.sleep(0.5 * travailleurs)               # chaque processus ouvre ses propres connexions

    def arreter(self) -> None:
        if self.processus.poll() is None:
            os.killpg(self.processus.pid, signal.SIGINT)
            try:
                self.processus.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(self.processus.pid, signal.SIGKILL)
                self.processus.wait()
        self.journal.close()


def _pc(valeurs: list[float], q: float) -> float:
    valeurs = [v for v in valeurs if not math.isnan(v)]
    return round(centile(valeurs, q), 3) if valeurs else float("nan")


def mesurer(pool, serveur: Serveur, cles: list[str], charge: str, clients: int, duree: float,
            echauffement: float) -> dict:
    serie = uuid.uuid4().hex[:8]                     # questions propres à cette mesure : le cache part vide
    depart = time.time() + 1.5
    taches = [(serveur.port, cles[i], charge, serie, i, depart, depart + duree, echauffement, 1000 * clients + i)
              for i in range(clients)]
    resultats = pool.map(charge_client.client_depuis_tuple, taches, chunksize=1)
    mesures = [m for r in resultats for m in r]
    fenetre = duree - echauffement
    client = [m[0] for m in mesures if m[3] == 200]
    passerelle = [m[1] for m in mesures if m[3] == 200]
    verdicts = [m[2] for m in mesures]
    servis = sum(v in ("servi", "cache") for v in verdicts)
    return {
        "charge": charge, "travailleurs": serveur.travailleurs, "clients": clients, "duree_s": fenetre,
        "requetes": len(mesures), "servis": servis, "debit_par_s": round(servis / fenetre, 1),
        "client_p50_ms": _pc(client, 50), "client_p95_ms": _pc(client, 95), "client_p99_ms": _pc(client, 99),
        "passerelle_p50_ms": _pc(passerelle, 50), "passerelle_p95_ms": _pc(passerelle, 95),
        "passerelle_p99_ms": _pc(passerelle, 99),
        "part_cache": round(verdicts.count("cache") / servis, 4) if servis else 0.0,
        "refus": sum(m[3] in (401, 403, 404, 409, 429) for m in mesures),
        "erreurs": sum(m[3] not in (200, 401, 403, 404, 409, 429) for m in mesures),
    }


def machine() -> dict:
    with open("/proc/cpuinfo", encoding="utf-8") as f:
        modele = next((l.split(":", 1)[1].strip() for l in f if l.startswith("model name")), platform.processor())
    import redis
    import starlette
    import uvicorn
    return {"date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "processeur": modele,
            "coeurs_logiques": os.cpu_count(), "systeme": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(), "uvicorn": uvicorn.__version__, "starlette": starlette.__version__,
            "redis_py": redis.__version__}


def figures(lignes: list[dict]) -> list:
    from . import figures as F
    chemins = []
    clients = sorted({l["clients"] for l in lignes})
    travailleurs = sorted({l["travailleurs"] for l in lignes})

    def serie(charge: str, t: int, champ: str) -> list[float]:
        return [next(l[champ] for l in lignes if (l["charge"], l["travailleurs"], l["clients"]) == (charge, t, c))
                for c in clients]

    series_debit, series_p95 = {}, {}
    for charge in ("miss", "hit"):
        for t in travailleurs:
            nom = f"{NOMS[charge]}, {t} processus"
            series_debit[nom] = serie(charge, t, "debit_par_s")
            series_p95[nom] = serie(charge, t, "client_p95_ms")
    marges = (0.09, 0.14, 0.62, 0.60)   # place à droite pour le nom de chaque courbe
    fig, ax = F.figure("Appels servis par seconde selon le nombre de clients simultanés",
                       "API compatible OpenAI, modèles simulés sans attente ; mesures de 8 s", log_x=True,
                       marges=marges)
    F.courbes(ax, clients, series_debit, colonnes_de_legende=2)
    ax.set_xticks(clients, [str(c) for c in clients])
    F.axes_francais(ax, x=False)
    chemins.append(F.enregistrer(fig, "charge_debit"))
    fig, ax = F.figure("Durée d'un appel vue par le client, 95e centile (ms)",
                       "aller-retour HTTP complet, selon le nombre de clients simultanés", log_x=True,
                       marges=marges)
    F.courbes(ax, clients, series_p95, colonnes_de_legende=2)
    ax.set_xticks(clients, [str(c) for c in clients])
    F.axes_francais(ax, x=False)
    chemins.append(F.enregistrer(fig, "charge_latence_client"))
    t = travailleurs[0]
    groupes = [NOMS[c] for c in ("miss", "mixte", "hit")]
    un_client = {f"p{q}": [next(l[f"passerelle_p{q}_ms"] for l in lignes if (l["charge"], l["travailleurs"], l["clients"])
                                == (c, t, 1)) for c in ("miss", "mixte", "hit")] for q in (50, 95, 99)}
    fig, ax = F.figure("Durée passée dans la passerelle par appel (ms), un client",
                       "contrôles, cache, journal Cassandra et solde Redis ; hors attente du fournisseur")
    F.colonnes_groupees(ax, groupes, un_client)
    chemins.append(F.enregistrer(fig, "charge_duree_passerelle"))
    return chemins


def _fr(valeur: float, decimales: int = 2) -> str:
    return f"{valeur:,.{decimales}f}".replace(",", "\u202f").replace(".", ",")


def resume_markdown(lignes: list[dict], infos: dict, profil: str) -> str:
    def ligne(charge, t, c):
        return next((l for l in lignes if (l["charge"], l["travailleurs"], l["clients"]) == (charge, t, c)), None)
    t_max = max(l["travailleurs"] for l in lignes)
    meilleur = max(lignes, key=lambda l: l["debit_par_s"])
    seul_miss, seul_mixte = ligne("miss", 1, 1), ligne("mixte", 1, 1)
    total = sum(l["requetes"] for l in lignes)
    sans_incident = all(l["refus"] == 0 and l["erreurs"] == 0 for l in lignes)
    texte = [
        "# Essais de charge de l'API (partie 2, E4)", "",
        f"Mesures du {infos['date']}, profil « {profil} ». Protocole : docstring de "
        "`src/aiguilleur/experiences/charge.py` et `docs/partie2.md`. Tableau complet : "
        f"`charge_mesures{'' if profil == 'complet' else '_' + profil}.csv`.", "",
        f"Poste : {infos['processeur']}, {infos['coeurs_logiques']} cœurs logiques, {infos['systeme']}, Python "
        f"{infos['python']}, uvicorn {infos['uvicorn']}. Cassandra et Redis sur le même poste, un nœud chacun.", "",
        "## Chiffres retenus", "",
        f"- Débit maximal : {milliers(int(meilleur['debit_par_s']))} appels servis par seconde "
        f"(charge « {meilleur['charge']} », {meilleur['travailleurs']} processus, {meilleur['clients']} clients).",
        f"- Durée passée dans la passerelle, un client, sans réutilisation : {_fr(seul_miss['passerelle_p50_ms'])} ms "
        f"au 50e centile, {_fr(seul_miss['passerelle_p95_ms'])} ms au 95e, {_fr(seul_miss['passerelle_p99_ms'])} ms "
        f"au 99e (aller-retour HTTP complet : {_fr(seul_miss['client_p95_ms'])} ms au 95e centile).",
        f"- Part des appels servie par le cache, trafic mixte, un client : {_fr(100 * seul_mixte['part_cache'], 1)} % "
        "(70 % des requêtes à température 0, 500 questions, loi de Zipf).",
        f"- Requêtes envoyées pendant les mesures : {milliers(total)}, "
        + ("sans refus ni erreur." if sans_incident else
           f"avec {sum(l['refus'] for l in lignes)} refus et {sum(l['erreurs'] for l in lignes)} erreurs."), "",
        "## Par configuration", "",
        "| charge | processus | clients | appels/s | client p50 | client p95 | client p99 | passerelle p50 | passerelle p95 | passerelle p99 | cache |",
        "|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|",
    ]
    for l in lignes:
        texte.append(f"| {l['charge']} | {l['travailleurs']} | {l['clients']} | {_fr(l['debit_par_s'], 0)} | "
                     + " | ".join(_fr(l[c]) for c in ("client_p50_ms", "client_p95_ms", "client_p99_ms", "passerelle_p50_ms",
                                                       "passerelle_p95_ms", "passerelle_p99_ms"))
                     + f" | {_fr(100 * l['part_cache'], 1)} % |")
    texte += ["", "Durées en millisecondes. « client » : aller-retour HTTP vu par le client ; « passerelle » : "
              "`passerelle_ms` renvoyé par l'API (temps de la passerelle et des deux bases, hors fournisseur).",
              f"Avec {t_max} processus et plus de 16 clients, le débit est une borne basse : clients, serveur et bases "
              "se partagent les mêmes cœurs.", ""]
    return "\n".join(texte)


def lire_mesures(nom: str = "charge_mesures") -> list[dict]:
    """Relit un CSV de mesures avec les types d'origine (pour refaire les figures sans mesurer)."""
    import csv
    entiers = {"travailleurs", "clients", "requetes", "servis", "refus", "erreurs"}
    with open(RESULTATS / f"{nom}.csv", encoding="utf-8") as f:
        return [{k: (v if k == "charge" else int(v) if k in entiers else float(v)) for k, v in l.items()}
                for l in csv.DictReader(f)]


def lancer(args) -> int:
    if getattr(args, "figures", False):
        A.titre("Figures des essais de charge, refaites depuis resultats/charge_mesures.csv")
        for chemin in figures(lire_mesures()):
            A.note(f"  {chemin.relative_to(RACINE) if chemin.is_relative_to(RACINE) else chemin}")
        return 0
    profil = dict(PROFILS[args.profil])
    if args.duree:
        profil["duree"] = args.duree
    A.titre(f"Essais de charge de l'API, profil « {args.profil} »")
    A.note(f"banc : keyspace {KEYSPACE}, base Redis {BASE_REDIS}, préfixe {PREFIXE} ; "
           f"{len(profil['charges'])} charges × {len(profil['clients'])} niveaux de clients × "
           f"{len(profil['travailleurs'])} configurations du serveur, {profil['duree']:g} s chacune")
    debut = time.perf_counter()
    ctx = ouvrir_banc("petit", 7, KEYSPACE, base_redis=BASE_REDIS, prefixe=PREFIXE)
    lignes = []
    try:
        n_clients = max(profil["clients"])
        cles = [application_d_essai(ctx, "charge-app", "charge", budget="10000000.00", quota=100_000_000,
                                    modeles=("aquilon-moyen", "ceres-flash", "aquilon-petit")) for _ in range(n_clients)]
        contexte_mp = multiprocessing.get_context("spawn")
        with contexte_mp.Pool(n_clients) as pool:
            for t in profil["travailleurs"]:
                serveur = Serveur(t)
                A.sous_titre(f"Serveur : {t} processus uvicorn, port {serveur.port}")
                try:
                    for charge in profil["charges"]:
                        for c in profil["clients"]:
                            l = mesurer(pool, serveur, cles, charge, c, profil["duree"], profil["echauffement"])
                            lignes.append(l)
                            print(f"  {charge:<6} {c:>3} client(s)  {l['debit_par_s']:>8.1f} appels/s   "
                                  f"client p95 {l['client_p95_ms']:>7.2f} ms   passerelle p50/p95/p99 "
                                  f"{l['passerelle_p50_ms']:.2f} / {l['passerelle_p95_ms']:.2f} / {l['passerelle_p99_ms']:.2f} ms"
                                  f"   cache {100 * l['part_cache']:>5.1f} %   refus {l['refus']}  erreurs {l['erreurs']}",
                                  flush=True)
                finally:
                    serveur.arreter()
    finally:
        fermer_banc(ctx)
    infos = machine()
    suffixe = "" if args.profil == "complet" else f"_{args.profil}"
    fichiers = [ecrire_csv(f"charge_mesures{suffixe}", lignes)]
    (RESULTATS / f"charge_machine{suffixe}.json").write_text(json.dumps(infos, ensure_ascii=False, indent=2) + "\n",
                                                            encoding="utf-8")
    fichiers.append(RESULTATS / f"charge_machine{suffixe}.json")
    resume = RESULTATS / f"charge_resume{suffixe}.md"
    resume.write_text(resume_markdown(lignes, infos, args.profil), encoding="utf-8")
    fichiers.append(resume)
    if args.profil == "complet" and not args.sans_figures:
        fichiers += figures(lignes)
    A.sous_titre(f"Fichiers écrits ({time.perf_counter() - debut:.0f} s)")
    for f in fichiers:
        A.note(str(f.relative_to(RACINE)))
    return 0
