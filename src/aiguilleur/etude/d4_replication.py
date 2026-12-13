"""Étude D4 — Réplication de Redis, WAIT et bascule par Sentinel.

Questions
    Un primaire et deux réplicas : de combien une lecture sur un réplica est-elle en retard ? Que garantit
    WAIT, et à quel prix ? Quand le primaire disparaît, combien de temps les écritures sont-elles
    impossibles, et une écriture acquittée peut-elle être perdue ? Que se passe-t-il sans quorum de Sentinels ?

Protocole
    Trois Redis (un primaire, deux réplicas, journal AOF comme le Redis du projet) et trois Sentinels
    (quorum de deux, primaire déclaré absent après 2 s sans réponse) dans des conteneurs jetables.
    a) 2 000 fois : écriture sur le primaire, lecture immédiate sur un réplica ; on compte les lectures qui
       ne voient pas encore l'écriture — sans WAIT, avec WAIT 1, avec WAIT 2 — et la durée de l'écriture.
    b) Les deux réplicas sont figés (ils ne répondent plus) : une écriture, puis WAIT 1 avec un délai de
       300 ms.
    c) Écritures acquittées puis perdues : les réplicas sont coupés du réseau, le primaire acquitte cinq
       incréments, WAIT est interrogé ; le primaire reçoit SIGKILL, le réseau est rétabli et Sentinel
       promeut un réplica. L'ancien primaire est ensuite redémarré.
    d) Bascule sous trafic, trois fois : un client incrémente un compteur toutes les 5 ms en demandant
       l'adresse du primaire aux Sentinels ; le primaire reçoit SIGKILL.
    e) Deux Sentinels sur trois arrêtés, puis arrêt du primaire : la bascule a-t-elle lieu ? Les deux
       Sentinels sont ensuite redémarrés.

Limites
    Tout est sur une machine : la réplication prend quelques dizaines de microsecondes, contre des
    millisecondes entre deux sites, et les retards du point a) seraient plus fréquents en production.
    Un conteneur « figé » imite un serveur qui ne répond plus, mais son système continue de recevoir les
    octets : pour perdre réellement des écritures (point c), il a fallu couper le réseau des réplicas.
    Les pannes sont provoquées une à une ; une vraie coupure de réseau peut isoler le primaire avec une
    partie des clients, cas qui n'est pas reproduit ici.
"""

from __future__ import annotations

import statistics
import threading
import time

import redis
from redis.sentinel import Sentinel

from .. import affichage as A
from ..experiences import figures as F
from ..experiences.mesures import centile, ecrire_csv, milliers, ms
from . import conteneurs as C

TITRE = "Réplication, WAIT et Sentinel"
GROUPE = "aiguilleur"
NOEUDS = {"redis-1": C.adresse(31), "redis-2": C.adresse(32), "redis-3": C.adresse(33)}
SENTINELLES = {"sentinelle-1": C.adresse(41), "sentinelle-2": C.adresse(42), "sentinelle-3": C.adresse(43)}
OPTIONS = ("--save", "", "--appendonly", "yes")        # journal AOF, fsync chaque seconde : comme le Redis du projet
ABSENT_APRES_MS, DELAI_DE_BASCULE_MS = 2000, 4000
CLE, COMPTEUR = "etude:valeur", "etude:compteur"


def client(nom: str, delai: float = 1.0) -> redis.Redis:
    return redis.Redis(host=NOEUDS[nom], port=6379, decode_responses=True, socket_timeout=delai,
                       socket_connect_timeout=delai)


def nom_de(ip: str) -> str:
    return next(nom for nom, adresse in NOEUDS.items() if adresse == ip)


def role(nom: str) -> str:
    return {"master": "primaire", "slave": "réplica"}[client(nom).info("replication")["role"]]


def sentinelles(noms=SENTINELLES) -> Sentinel:
    return Sentinel([(SENTINELLES[nom], 26379) for nom in noms], socket_timeout=0.5, decode_responses=True)


def etat_selon(nom_de_la_sentinelle: str) -> dict:
    """Ce qu'un Sentinel donné sait du primaire (commande SENTINEL MASTER)."""
    s = redis.Redis(host=SENTINELLES[nom_de_la_sentinelle], port=26379, decode_responses=True, socket_timeout=1)
    try:
        return s.sentinel_master(GROUPE)
    finally:
        s.close()


def primaire_annonce(sentinel: Sentinel) -> str:
    return nom_de(sentinel.discover_master(GROUPE)[0])


def lancer_sentinelle(nom: str) -> None:
    primaire = NOEUDS["redis-1"]
    reglages = (f"port 26379\\nsentinel monitor {GROUPE} {primaire} 6379 2\\n"
                f"sentinel down-after-milliseconds {GROUPE} {ABSENT_APRES_MS}\\n"
                f"sentinel failover-timeout {GROUPE} {DELAI_DE_BASCULE_MS}\\n")
    # Le fichier n'est écrit qu'au premier démarrage : Sentinel y consigne ensuite ce qu'il apprend
    # (réplicas, autres Sentinels, primaire courant) et le retrouve s'il redémarre.
    C.lancer(nom, C.IMAGE_REDIS, SENTINELLES[nom],
             ("sh", "-c", f"[ -f /data/sentinel.conf ] || printf '{reglages}' > /data/sentinel.conf; "
                          "exec redis-sentinel /data/sentinel.conf"))


def monter() -> Sentinel:
    C.lancer("redis-1", C.IMAGE_REDIS, NOEUDS["redis-1"], ("redis-server", *OPTIONS))
    C.attendre(client("redis-1").ping, 30, pas=0.1, quoi="démarrage du primaire")
    for nom in ("redis-2", "redis-3"):
        C.lancer(nom, C.IMAGE_REDIS, NOEUDS[nom], ("redis-server", *OPTIONS, "--replicaof", NOEUDS["redis-1"], "6379"))
    C.attendre(lambda: client("redis-1").info("replication")["connected_slaves"] == 2, 30, pas=0.1,
               quoi="rattachement des réplicas")
    for nom in SENTINELLES:
        lancer_sentinelle(nom)
    sentinel = sentinelles()

    def au_complet() -> bool:
        return all(e["num-slaves"] == 2 and e["num-other-sentinels"] == 2 for e in map(etat_selon, SENTINELLES))

    C.attendre(au_complet, 40, pas=0.2, quoi="découverte mutuelle des Sentinels")
    return sentinel


def attendre_replicas(nom_du_primaire: str, combien: int = 2, delai: float = 60) -> float:
    """Attend que le primaire ait de nouveau ses réplicas, à jour."""
    def prets() -> bool:
        info = client(nom_du_primaire).info("replication")
        return info["role"] == "master" and info["connected_slaves"] == combien and all(
            info[f"slave{i}"]["state"] == "online" for i in range(combien))
    return C.attendre(prets, delai, pas=0.2, quoi="retour des réplicas")


# --- a) retard de réplication et coût de WAIT -----------------------------------------------------------

def retard(primaire: redis.Redis, replica: redis.Redis, replicas_attendus: int, essais: int = 2000) -> dict:
    en_retard, durees = 0, []
    for i in range(essais):
        debut = time.perf_counter()
        primaire.set(CLE, i)
        if replicas_attendus:
            primaire.wait(replicas_attendus, 100)
        durees.append((time.perf_counter() - debut) * 1000)
        en_retard += replica.get(CLE) != str(i)
    return {"ecriture": "SET" if not replicas_attendus else f"SET puis WAIT {replicas_attendus} 100", "essais": essais,
            "lectures_en_retard": en_retard, "part_pct": round(en_retard / essais * 100, 1),
            "mediane_ms": round(statistics.median(durees), 4), "p95_ms": round(centile(durees, 95), 4)}


# --- b) réplicas figés ---------------------------------------------------------------------------------------

def replicas_figes(primaire: redis.Redis, replicas: list[str]) -> list[list]:
    etapes = []
    for nom in replicas:
        C.figer(nom)
    debut = time.perf_counter()
    primaire.set(CLE, "écrit pendant que les réplicas sont figés")
    etapes.append(["SET sur le primaire", "acceptée", ms((time.perf_counter() - debut) * 1000)])
    debut = time.perf_counter()
    acquittements = primaire.wait(1, 300)
    etapes.append(["WAIT 1 300", f"{acquittements} réplica a acquitté", ms((time.perf_counter() - debut) * 1000)])
    etapes.append(["GET sur le primaire", f"« {primaire.get(CLE)} »", "—"])
    for nom in replicas:
        C.reprendre(nom)
    debut = time.perf_counter()
    acquittements = primaire.wait(2, 2000)
    etapes.append(["réplicas relâchés, WAIT 2 2000", f"{acquittements} réplicas ont acquitté",
                   ms((time.perf_counter() - debut) * 1000)])
    return etapes


# --- c) écritures acquittées puis perdues --------------------------------------------------------------------

def ecritures_perdues(sentinel: Sentinel) -> tuple[list[list], dict]:
    ancien = primaire_annonce(sentinel)
    replicas = [nom for nom in NOEUDS if nom != ancien]
    p = client(ancien)
    p.set(COMPTEUR, 100)
    etapes = [[f"compteur mis à 100 sur {ancien}, WAIT 2 1000", f"{p.wait(2, 1000)} réplicas ont acquitté", "100"]]
    for nom in replicas:
        C.couper_du_reseau(nom)
    for _ in range(5):
        valeur = p.incr(COMPTEUR)
    etapes.append(["réplicas coupés du réseau ; 5 INCR", "5 acquittements du primaire", str(valeur)])
    etapes.append(["WAIT 1 300", f"{p.wait(1, 300)} réplica a acquitté", str(valeur)])
    C.tuer(ancien)
    debut = time.perf_counter()
    for nom in replicas:
        C.rendre_le_reseau(nom, NOEUDS[nom])
    C.attendre(lambda: primaire_annonce(sentinel) != ancien, 40, pas=0.05, quoi="bascule")
    duree = time.perf_counter() - debut
    nouveau = primaire_annonce(sentinel)
    sur_le_nouveau = int(client(nouveau).get(COMPTEUR))
    etapes.append([f"{ancien} tué, réseau rétabli", f"{nouveau} promu après {F.fr(duree, 1)} s", str(sur_le_nouveau)])
    C.demarrer(ancien)
    C.attendre(client(ancien).ping, 30, pas=0.05, quoi="redémarrage de l'ancien primaire")
    juste_apres = (role(ancien), int(client(ancien).get(COMPTEUR) or 0))
    etapes.append([f"{ancien} redémarre et relit son journal", f"il se croit {juste_apres[0]}", str(juste_apres[1])])
    debut = time.perf_counter()
    C.attendre(lambda: role(ancien) == "réplica" and client(ancien).info("replication")["master_link_status"] == "up",
               60, pas=0.1, quoi="reconversion de l'ancien primaire")
    conversion = time.perf_counter() - debut
    apres = int(client(ancien).get(COMPTEUR))
    etapes.append([f"Sentinel le rattache à {nouveau}", f"réplica après {F.fr(conversion, 1)} s", str(apres)])
    attendre_replicas(nouveau)
    return etapes, {"acquittees": valeur, "sur_le_nouveau_primaire": sur_le_nouveau, "perdues": valeur - sur_le_nouveau,
                    "bascule_s": round(duree, 2), "reconversion_s": round(conversion, 2), "debut": debut}


# --- d) bascule sous trafic -----------------------------------------------------------------------------------

def bascule_sous_trafic(sentinel: Sentinel, avant: float = 2.0, apres: float = 9.0) -> dict:
    ancien = primaire_annonce(sentinel)
    client(ancien).set(COMPTEUR, 0)
    maitre = sentinel.master_for(GROUPE, socket_timeout=0.25, socket_connect_timeout=0.25, decode_responses=True)
    journal: list[tuple[float, bool, object]] = []
    annonces: list[tuple[float, str]] = []
    fin = threading.Event()

    def ecrire() -> None:
        while not fin.is_set():
            instant = time.perf_counter()
            try:
                journal.append((instant, True, maitre.incr(COMPTEUR)))
            except Exception as erreur:                # connexion refusée, délai dépassé, aucun primaire annoncé…
                journal.append((instant, False, type(erreur).__name__))
            time.sleep(0.005)

    def observer() -> None:
        veilleur = sentinelles()
        while not fin.is_set():
            try:
                annonces.append((time.perf_counter(), primaire_annonce(veilleur)))
            except Exception:
                annonces.append((time.perf_counter(), "aucun"))
            time.sleep(0.05)

    fils = [threading.Thread(target=ecrire), threading.Thread(target=observer)]
    for fil in fils:
        fil.start()
    time.sleep(avant)
    arret = time.perf_counter()
    C.tuer(ancien)
    time.sleep(apres)
    fin.set()
    for fil in fils:
        fil.join()

    premier_echec = next(t for t, ok, _ in journal if not ok and t >= arret - 0.5)
    acquittee = max(v for t, ok, v in journal if ok and t < premier_echec)
    reprise, valeur_a_la_reprise = next((t, v) for t, ok, v in journal if ok and t > premier_echec)
    annonce, nouveau = next((t, nom) for t, nom in annonces if t > arret and nom not in (ancien, "aucun"))
    echecs = sum(1 for t, ok, _ in journal if not ok)
    # Le nœud tué revient : Sentinel en fait un réplica du nouveau primaire.
    C.demarrer(ancien)
    C.attendre(lambda: role(ancien) == "réplica" and client(ancien).info("replication")["master_link_status"] == "up",
               60, pas=0.2, quoi="retour de l'ancien primaire")
    attendre_replicas(nouveau)
    return {"ancien_primaire": ancien, "nouveau_primaire": nouveau, "arret": arret,
            "acquittees_avant": acquittee, "indisponible_s": round(reprise - arret, 2),
            "annonce_s": round(annonce - arret, 2), "tentatives_echouees": echecs,
            "perdues": acquittee - (valeur_a_la_reprise - 1),
            "points": [(round(t - arret, 4), v) for t, ok, v in journal if ok]}


# --- e) sans quorum de Sentinels -----------------------------------------------------------------------------

def sans_quorum(sentinel: Sentinel, attente: float = 8.0) -> tuple[list[list], str]:
    ancien = primaire_annonce(sentinel)
    replicas = [nom for nom in NOEUDS if nom != ancien]
    C.arreter("sentinelle-2", delai=5)
    C.arreter("sentinelle-3", delai=5)
    C.tuer(ancien)
    time.sleep(attente)
    seule = etat_selon("sentinelle-1")
    avis = "absent selon lui seul" if seule["is_sdown"] and not seule["is_odown"] else f"drapeaux {seule['flags']}"
    etapes = [[f"2 Sentinels arrêtés, {ancien} tué, {attente:.0f} s d'attente",
               f"primaire : {nom_de(seule['ip'])}, {avis}", ", ".join(f"{nom} {role(nom)}" for nom in replicas)]]
    debut = time.perf_counter()
    C.demarrer("sentinelle-2")
    C.demarrer("sentinelle-3")
    C.attendre(lambda: nom_de(etat_selon("sentinelle-1")["ip"]) != ancien, 60, pas=0.1, quoi="bascule après retour du quorum")
    duree = time.perf_counter() - debut
    nouveau = nom_de(etat_selon("sentinelle-1")["ip"])
    C.attendre(lambda: role(nouveau) == "primaire", 20, pas=0.1, quoi="promotion")
    etapes.append(["les deux Sentinels redémarrent", f"primaire : {nouveau}, promu après {F.fr(duree, 1)} s",
                   ", ".join(f"{nom} {role(nom)}" for nom in replicas)])
    return etapes, ancien


def executer() -> dict:
    A.titre(f"Étude D4. {TITRE}")
    sentinel = monter()
    primaire, replica = client("redis-1"), client("redis-2")
    A.note("En service : redis-1 (primaire), redis-2 et redis-3 (réplicas), tous trois avec journal AOF ; trois "
           f"Sentinels (quorum 2, primaire déclaré absent après {ABSENT_APRES_MS / 1000:.0f} s sans réponse).")

    A.sous_titre("a) Lire sur un réplica juste après avoir écrit sur le primaire")
    retards = [retard(primaire, replica, n) for n in (0, 1, 2)]
    A.tableau([[l["ecriture"], milliers(l["essais"]), l["lectures_en_retard"], f"{F.fr(l['part_pct'], 1)} %",
                ms(l["mediane_ms"]), ms(l["p95_ms"])] for l in retards],
              ["écriture sur le primaire", "essais", "lectures en retard", "part", "durée médiane", "95e centile"])
    A.note("lectures en retard : le réplica redis-2 ne rend pas encore la valeur qui vient d'être acquittée par le "
           "primaire · durée : celle de l'écriture, WAIT compris.")

    A.sous_titre("b) Les deux réplicas ne répondent plus : que dit WAIT ?")
    A.tableau(replicas_figes(primaire, ["redis-2", "redis-3"]), ["étape", "résultat", "durée"])
    A.note("WAIT rend le nombre de réplicas qui ont acquitté ; à l'expiration du délai, l'écriture n'est pas annulée.")
    attendre_replicas("redis-1")

    A.sous_titre("c) Cinq écritures acquittées, puis perdues à la bascule")
    etapes_perdues, perdues = ecritures_perdues(sentinel)
    A.tableau(etapes_perdues, ["étape", "résultat", "compteur"])
    A.note(f"{perdues['perdues']} écritures acquittées par le primaire n'existent plus nulle part. Le seul signe "
           "avant-coureur était le résultat de WAIT (0 réplica).")

    A.sous_titre("d) Bascule sous trafic : le primaire est tué pendant qu'un client écrit toutes les 5 ms")
    bascules = []
    for essai in range(3):
        time.sleep(max(0.0, 2 * DELAI_DE_BASCULE_MS / 1000 + 1 - (time.perf_counter() - perdues["debut"])))
        bascule = bascule_sous_trafic(sentinel)
        perdues["debut"] = bascule["arret"]
        bascules.append({"essai": essai + 1, **bascule})
    A.tableau([[b["essai"], b["ancien_primaire"], b["nouveau_primaire"], milliers(b["acquittees_avant"]),
                f"{F.fr(b['annonce_s'], 2)} s", f"{F.fr(b['indisponible_s'], 2)} s", b["tentatives_echouees"], b["perdues"]]
               for b in bascules],
              ["essai", "primaire tué", "promu", "acquittées avant", "annonce", "sans écriture", "refusées", "perdues"])
    A.note("annonce : délai après lequel les Sentinels donnent l'adresse du nouveau primaire · sans écriture : délai "
           "entre l'arrêt et la première écriture réussie · refusées : tentatives d'écriture échouées dans "
           "l'intervalle · perdues : écritures acquittées avant l'arrêt et absentes du nouveau primaire.")

    A.sous_titre("e) Sans quorum de Sentinels")
    etapes_quorum, tue = sans_quorum(sentinel)
    A.tableau(etapes_quorum, ["étape", "ce que dit sentinelle-1", "autres Redis"],
              largeurs_max={"étape": 30, "ce que dit sentinelle-1": 28, "autres Redis": 30})
    A.note("Un Sentinel seul peut soupçonner la panne ; il en faut deux pour la déclarer (quorum) et une majorité "
           "pour autoriser la bascule. Tant qu'elle manque, les réplicas restent réplicas : aucune écriture possible.")

    premiere = bascules[0]
    fig, ax = F.figure("Écritures acquittées pendant une bascule Sentinel",
                       f"Compteur incrémenté toutes les 5 ms ; le primaire est tué à t = 0 (essai 1 sur {len(bascules)})",
                       hauteur=3.4, marges=(0.10, 0.15, 0.85, 0.60))
    temps = [t for t, _ in premiere["points"]]
    F.courbes(ax, temps, {"écritures acquittées": [v for _, v in premiere["points"]]}, marqueurs=False, escalier=True,
              etiquettes_de_fin=False)
    ax.axvspan(0, premiere["indisponible_s"], color=F.GRILLE, zorder=0)
    haut = ax.get_ylim()[1]
    ax.annotate(f"aucune écriture possible\npendant {F.fr(premiere['indisponible_s'], 1)} s",
                (premiere["indisponible_s"] / 2, haut * 0.80), ha="center", va="center", fontsize=8.5, color=F.ENCRE)
    ax.set_xlabel("temps écoulé depuis l'arrêt du primaire (s)", fontsize=8.5)
    ax.set_ylabel("écritures acquittées", fontsize=8.5, color=F.ENCRE_2)
    F.axes_francais(ax)
    figure_1 = F.enregistrer(fig, "d4_bascule_sous_trafic")

    C.supprimer(*NOEUDS, *SENTINELLES)
    tables = {
        "d4_retard_de_replication": ecrire_csv("d4_retard_de_replication", retards),
        "d4_bascules": ecrire_csv("d4_bascules", [{k: v for k, v in b.items() if k not in ("points", "arret")}
                                                  for b in bascules]),
        "d4_bascule_essai_1": ecrire_csv("d4_bascule_essai_1", [{"t_s": t, "acquittees": v} for t, v in premiere["points"]]),
    }
    return {"tables": tables, "figures": [figure_1], "retards": retards, "perdues": perdues,
            "bascules": [{k: v for k, v in b.items() if k != "points"} for b in bascules]}
