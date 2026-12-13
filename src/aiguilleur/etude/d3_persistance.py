"""Étude D3 — Persistance de Redis : ce que coûte chaque réglage, ce qui survit à un arrêt brutal.

Questions
    Le Redis du projet garde des compteurs (budgets, quotas), des réservations et des caches. Que reste-t-il
    après un arrêt brutal du serveur, selon le réglage de persistance ? Et que coûte chaque réglage à
    l'écriture ?

Protocole
    Quatre Redis jetables, identiques sauf la persistance : aucune ; RDB (instantané déclenché par BGSAVE) ;
    AOF avec fsync chaque seconde (le réglage du projet) ; AOF avec fsync à chaque écriture.
    a) Le journal AOF : quatre commandes sur le budget d'une équipe, puis lecture du fichier journal.
    b) Coût d'une écriture : 3 000 SET d'une valeur de 100 octets envoyés à la suite (médiane, 95e
       centile) ; puis la première écriture qui suit une pause d'une seconde et de cinq secondes (six essais
       chacune), puisqu'une passerelle peu sollicitée écrit de cette façon.
    c) Arrêt brutal : un compteur est incrémenté pendant une seconde ; (RDB seulement : BGSAVE, attendu
       jusqu'à ce que LASTSAVE change) ; il est incrémenté une seconde de plus ; le serveur reçoit SIGKILL
       juste après le dernier acquittement ; il est redémarré et le compteur est relu.

Limites
    SIGKILL arrête le processus Redis, pas la machine : ce que Redis a remis au système d'exploitation
    (write) finit sur le disque même si fsync n'a pas encore eu lieu. La perte d'« environ une seconde »
    du réglage everysec ne se produit qu'en cas de panne de la machine (coupure de courant), que ce banc
    ne peut pas reproduire. Les durées dépendent du disque (ici un SSD NVMe, système de fichiers ext4) :
    sur un disque plus lent, l'écart entre les réglages serait plus grand.
"""

from __future__ import annotations

import statistics
import threading
import time

import redis

from .. import affichage as A
from ..experiences import figures as F
from ..experiences.mesures import centile, ecrire_csv, milliers, ms
from . import conteneurs as C

TITRE = "Persistance de Redis"
SANS, RDB, CHAQUE_SECONDE, TOUJOURS = "aucune persistance", "RDB (BGSAVE)", "AOF, fsync par seconde", "AOF, fsync par écriture"
CONFIGURATIONS = {
    SANS: ("redis-sans", 21, ("--save", "", "--appendonly", "no")),
    RDB: ("redis-rdb", 22, ("--save", "", "--appendonly", "no")),
    CHAQUE_SECONDE: ("redis-everysec", 23, ("--save", "", "--appendonly", "yes", "--appendfsync", "everysec")),
    TOUJOURS: ("redis-always", 24, ("--save", "", "--appendonly", "yes", "--appendfsync", "always")),
}
REGLAGE = {SANS: 'save "" · appendonly no', RDB: 'save "" · appendonly no · BGSAVE',
           CHAQUE_SECONDE: "appendonly yes · appendfsync everysec", TOUJOURS: "appendonly yes · appendfsync always"}
VALEUR = "x" * 100
BUDGET = "aiguilleur:budget:recherche:2026-12"


def client(configuration: str) -> redis.Redis:
    return redis.Redis(host=C.adresse(CONFIGURATIONS[configuration][1]), port=6379, decode_responses=True,
                       socket_connect_timeout=2)


def monter() -> dict[str, redis.Redis]:
    clients = {}
    for configuration, (nom, octet, options) in CONFIGURATIONS.items():
        C.lancer(nom, C.IMAGE_REDIS, C.adresse(octet), ("redis-server", *options))
    for configuration in CONFIGURATIONS:
        clients[configuration] = client(configuration)
        C.attendre(clients[configuration].ping, 30, pas=0.1, quoi=f"démarrage de « {configuration} »")
    return clients


def journal_aof(r: redis.Redis) -> list[str]:
    """Quatre commandes du projet, puis ce que le fichier journal en a gardé."""
    r.hset(BUDGET, "plafond", 500_000_000)
    r.hincrby(BUDGET, "engage", 16_980)
    r.hincrby(BUDGET, "engage", -16_980)
    r.hincrby(BUDGET, "depense", 4_200)
    brut = C.executer_dans(CONFIGURATIONS[TOUJOURS][0], "sh", "-c", "cat /data/appendonlydir/*.incr.aof")
    commandes, mots = [], []
    for ligne in brut.splitlines():                   # protocole RESP : *n (nombre de mots), puis $longueur et mot
        if ligne.startswith("*"):
            if mots:
                commandes.append(" ".join(mots))
            mots = []
        elif not ligne.startswith("$"):
            mots.append(ligne)
    if mots:
        commandes.append(" ".join(mots))
    r.delete(BUDGET)
    return commandes


def rafale(r: redis.Redis, ecritures: int = 3000) -> dict:
    for i in range(100):
        r.set(f"etude:rafale:{i % 50}", VALEUR)
    durees, debut = [], time.perf_counter()
    for i in range(ecritures):
        t = time.perf_counter()
        r.set(f"etude:rafale:{i % 50}", VALEUR)
        durees.append((time.perf_counter() - t) * 1000)
    total = time.perf_counter() - debut
    return {"mesures": ecritures, "mediane_ms": round(statistics.median(durees), 4),
            "p95_ms": round(centile(durees, 95), 4), "par_seconde": round(ecritures / total)}


def apres_une_pause(r: redis.Redis, pause: float, essais: int, decalage: float, resultats: dict, cle) -> None:
    time.sleep(decalage)
    ecritures, lectures = [], []
    for _ in range(essais):
        time.sleep(pause)
        t = time.perf_counter()
        r.set("etude:pause", VALEUR)
        ecritures.append((time.perf_counter() - t) * 1000)
        time.sleep(pause)
        t = time.perf_counter()
        r.get("etude:pause")
        lectures.append((time.perf_counter() - t) * 1000)
    resultats[cle] = (statistics.median(ecritures), statistics.median(lectures))


def arret_brutal(configuration: str, r: redis.Redis, phase: float = 1.0) -> dict:
    nom = CONFIGURATIONS[configuration][0]
    compteur, acquitte = "etude:compteur", 0
    fin = time.perf_counter() + phase
    while time.perf_counter() < fin:
        acquitte = r.incr(compteur)
    a_l_instantane, duree_instantane = None, None
    if configuration == RDB:
        precedent, debut = r.lastsave(), time.perf_counter()
        a_l_instantane = acquitte
        r.bgsave()
        C.attendre(lambda: r.lastsave() != precedent, 30, pas=0.01, quoi="fin de l'instantané")
        duree_instantane = (time.perf_counter() - debut) * 1000
    fin = time.perf_counter() + phase
    while time.perf_counter() < fin:
        acquitte = r.incr(compteur)
    C.tuer(nom)                                       # SIGKILL : aucune sauvegarde de dernière minute
    debut = time.perf_counter()
    C.demarrer(nom)
    r = client(configuration)
    C.attendre(r.ping, 30, pas=0.02, quoi=f"redémarrage de « {configuration} »")
    redemarrage = time.perf_counter() - debut
    relu = int(r.get(compteur) or 0)
    return {"configuration": configuration, "reglage": REGLAGE[configuration], "acquittees": acquitte,
            "a_l_instantane": a_l_instantane, "duree_instantane_ms": duree_instantane, "relues": relu,
            "perdues": acquitte - relu, "redemarrage_s": round(redemarrage, 2)}


def executer() -> dict:
    A.titre(f"Étude D3. {TITRE}")
    clients = monter()
    A.note("Quatre Redis jetables démarrés : " + " ; ".join(f"{c} ({REGLAGE[c]})" for c in CONFIGURATIONS) + ".")

    A.sous_titre("a) Ce que contient le journal AOF après quatre commandes sur un budget")
    for commande in journal_aof(clients[TOUJOURS]):
        A.requete("AOF", commande)
    A.note("Le journal garde les commandes d'écriture elles-mêmes, dans l'ordre : au redémarrage, Redis les rejoue. "
           "(SELECT 0 désigne la base ; les lectures n'y figurent pas.)")

    A.sous_titre("b) Coût d'une écriture selon la persistance")
    couts = []
    for configuration, r in clients.items():
        if configuration == RDB:
            continue                                   # entre deux instantanés, RDB n'ajoute rien au chemin d'écriture
        couts.append({"configuration": configuration, **rafale(r)})
    pauses: dict = {}
    fils = [threading.Thread(target=apres_une_pause, args=(clients[c["configuration"]], pause, 6, 0.3 * i + 0.1 * j,
                                                           pauses, (c["configuration"], pause)))
            for i, c in enumerate(couts) for j, pause in enumerate((1.0, 5.0))]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join()
    for c in couts:
        c["ecriture_apres_1s_ms"], c["lecture_apres_1s_ms"] = (round(v, 3) for v in pauses[(c["configuration"], 1.0)])
        c["ecriture_apres_5s_ms"], c["lecture_apres_5s_ms"] = (round(v, 3) for v in pauses[(c["configuration"], 5.0)])
    A.tableau([[c["configuration"], milliers(c["mesures"]), ms(c["mediane_ms"]), ms(c["p95_ms"]), milliers(c["par_seconde"])]
               for c in couts], ["à la suite", "écritures", "médiane", "95e centile", "écritures par seconde"])
    A.tableau([[c["configuration"], ms(c["ecriture_apres_1s_ms"]), ms(c["lecture_apres_1s_ms"]),
                ms(c["ecriture_apres_5s_ms"]), ms(c["lecture_apres_5s_ms"])] for c in couts],
              ["après une pause", "écriture (1 s)", "lecture (1 s)", "écriture (5 s)", "lecture (5 s)"])
    A.note("Après une pause : médiane de six essais, chaque opération étant précédée d'une attente d'une ou de cinq "
           "secondes. La lecture donne le coût du réveil du client et du serveur, sans écriture sur disque.")

    A.sous_titre("c) Arrêt brutal (SIGKILL) : que retrouve-t-on au redémarrage ?")
    arrets = [arret_brutal(configuration, r) for configuration, r in clients.items()]
    A.tableau([[a["configuration"], milliers(a["acquittees"]), milliers(a["relues"]), milliers(a["perdues"]),
                f"{F.fr(a['redemarrage_s'], 2)} s"] for a in arrets],
              ["configuration", "INCR acquittés", "relus au redémarrage", "perdus", "redémarrage"])
    rdb = next(a for a in arrets if a["configuration"] == RDB)
    A.note(f"RDB : l'instantané a été demandé après {milliers(rdb['a_l_instantane'])} incréments et s'est terminé en "
           f"{rdb['duree_instantane_ms']:.0f} ms ; tout ce qui a suivi est perdu. AOF : rien n'est perdu ici, y compris "
           "avec fsync chaque seconde — l'arrêt du processus ne fait pas disparaître ce que le système a déjà reçu "
           "(voir les limites).")

    fig, ax = F.figure("Coût d'une écriture Redis selon la persistance",
                       "Durée médiane d'un SET de 100 octets (ms, échelle logarithmique) : à la suite, ou après une pause",
                       hauteur=3.3, marges=(0.05, 0.14, 0.82, 0.56), log_x=True)
    F.points_par_ligne(ax, [c["configuration"] for c in couts],
                       {"écritures à la suite": [c["mediane_ms"] for c in couts],
                        "première écriture après une seconde de pause": [c["ecriture_apres_1s_ms"] for c in couts]},
                       etiqueter="première écriture après une seconde de pause", format_valeur=ms)
    ax.set_xlabel("durée médiane d'une écriture (ms)", fontsize=8.5)
    F.axes_francais(ax, y=False)
    figure_1 = F.enregistrer(fig, "d3_cout_d_une_ecriture")

    for r in clients.values():
        r.close()
    C.supprimer(*(nom for nom, _, _ in CONFIGURATIONS.values()))
    return {"tables": {"d3_cout_des_ecritures": ecrire_csv("d3_cout_des_ecritures", couts),
                       "d3_arret_brutal": ecrire_csv("d3_arret_brutal", arrets)},
            "figures": [figure_1], "couts": couts, "arrets": arrets}
