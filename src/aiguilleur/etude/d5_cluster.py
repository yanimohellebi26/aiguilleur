"""Étude D5 — Les clés du projet dans un Redis Cluster.

Questions
    Si le Redis du projet devenait un Redis Cluster (plusieurs primaires, 16 384 slots), où iraient ses
    clés, et ses opérations sur plusieurs clés (transactions, intersections d'index) seraient-elles
    encore possibles ? Que faudrait-il changer au nommage des clés ?

Protocole
    Trois primaires dans des conteneurs jetables, slots répartis par `redis-cli --cluster create`.
    a) Slot (CLUSTER KEYSLOT, CRC16 de la clé modulo 16 384) et primaire de chaque famille de clés.
    b) Les six opérations du projet qui touchent plusieurs clés sont rejouées sur la grappe telles
       qu'elles sont écrites (une transaction ou une commande multi-clés), puis avec des clés
       regroupées par une étiquette de hachage `{…}` : seule la partie entre accolades est hachée.

Limites
    Pas de réplicas ni de bascule ici (la bascule est étudiée en D4). Les étiquettes de hachage ne sont
    pas au programme du cours : elles sont présentées comme la réponse habituelle au problème mis en
    évidence, pas comme un choix déjà fait pour le projet.
"""

from __future__ import annotations

import redis

from .. import affichage as A
from ..experiences.mesures import ecrire_csv
from . import conteneurs as C

TITRE = "Les clés du projet dans un Redis Cluster"
NOEUDS = {"cluster-1": C.adresse(51), "cluster-2": C.adresse(52), "cluster-3": C.adresse(53)}
EMPREINTE = "3f9a2c7e"                     # début d'empreinte de clé d'API, pour l'exemple
JOUR, HEURE, MOIS = "2026-12-12", "2026121214", "2026-12"

FAMILLES = {
    "budget d'une équipe": f"aiguilleur:budget:donnees:{MOIS}",
    "appels en cours": "aiguilleur:appels:en_cours",
    "profil d'une clé d'API": f"aiguilleur:cle:{EMPREINTE}",
    "modèles autorisés d'une appli": "aiguilleur:app:sql-copilote:modeles",
    "quota (fenêtre courante)": f"aiguilleur:quota:{EMPREINTE}:29483521",
    "fiche d'un modèle": "aiguilleur:modele:aquilon-moyen",
    "index : tâche « code »": "aiguilleur:idx:modeles:tache:code",
    "index : modèles actifs": "aiguilleur:idx:modeles:statut:actif",
    "index : prix": "aiguilleur:idx:modeles:prix",
    "classement des modèles": f"aiguilleur:classement:modeles:{JOUR}",
    "statistiques du jour": f"aiguilleur:stats:jour:{JOUR}",
    "derniers appels": "aiguilleur:recents:appels",
}


def operations(etiquetees: bool) -> dict[str, list[tuple]]:
    """Les opérations multi-clés du projet ; avec `etiquetees`, les clés portent une étiquette de hachage."""
    if etiquetees:
        budget, en_cours = f"aiguilleur:{{donnees}}:budget:{MOIS}", "aiguilleur:{donnees}:appels:en_cours"
        profil, autorises = f"aiguilleur:{{sql-copilote}}:cle:{EMPREINTE}", "aiguilleur:{sql-copilote}:modeles"
        tache, actifs, prix, tmp = ("aiguilleur:{catalogue}:idx:tache:code", "aiguilleur:{catalogue}:idx:statut:actif",
                                    "aiguilleur:{catalogue}:idx:prix", "aiguilleur:{catalogue}:tmp:recherche")
        classement, stats_j, stats_h, recents = (f"aiguilleur:{{stats}}:classement:modeles:{JOUR}", f"aiguilleur:{{stats}}:jour:{JOUR}",
                                                 f"aiguilleur:{{stats}}:heure:{HEURE}", "aiguilleur:{stats}:recents")
    else:
        budget, en_cours = FAMILLES["budget d'une équipe"], FAMILLES["appels en cours"]
        profil, autorises = FAMILLES["profil d'une clé d'API"], FAMILLES["modèles autorisés d'une appli"]
        tache, actifs, prix, tmp = (FAMILLES["index : tâche « code »"], FAMILLES["index : modèles actifs"],
                                    FAMILLES["index : prix"], "aiguilleur:tmp:recherche:5be1")
        classement, stats_j, stats_h, recents = (FAMILLES["classement des modèles"], FAMILLES["statistiques du jour"],
                                                 f"aiguilleur:stats:heure:{HEURE}", FAMILLES["derniers appels"])
    marqueur = f"a1b2|donnees|{MOIS}|16980"
    return {
        "réserver le budget": [("MULTI",), ("HINCRBY", budget, "engage", 16980), ("ZADD", en_cours, 1, marqueur), ("EXEC",)],
        "solder : budget et marqueur": [("MULTI",), ("HINCRBY", budget, "engage", -12720), ("HINCRBY", budget, "depense", 4260),
                                        ("ZREM", en_cours, marqueur), ("EXEC",)],
        "solder : statistiques": [("MULTI",), ("ZINCRBY", classement, 1, "aquilon-moyen"), ("HINCRBY", stats_j, "appels", 1),
                                  ("HINCRBY", stats_h, "appels", 1), ("LPUSH", recents, "{}"), ("EXEC",)],
        "mettre le profil en cache": [("MULTI",), ("HSET", profil, "statut", "active"), ("SADD", autorises, "boree-code"),
                                      ("EXPIRE", profil, 300), ("EXPIRE", autorises, 300), ("EXEC",)],
        "chercher un modèle (index)": [("ZINTERSTORE", tmp, 3, prix, tache, actifs, "WEIGHTS", 1, 0, 0)],
        "compter un appel (quota)": [("MULTI",), ("INCR", FAMILLES["quota (fenêtre courante)"]),
                                     ("EXPIRE", FAMILLES["quota (fenêtre courante)"], 120), ("EXEC",)],
    }


def cles_de(commandes: list[tuple]) -> list[str]:
    cles = []
    for c in commandes:
        if c[0] == "ZINTERSTORE":
            cles += [c[1], *c[3:3 + int(c[2])]]
        elif len(c) > 1:
            cles.append(c[1])
    return list(dict.fromkeys(cles))


def monter() -> None:
    for nom, ip in NOEUDS.items():
        C.lancer(nom, C.IMAGE_REDIS, ip, ("redis-server", "--cluster-enabled", "yes", "--cluster-node-timeout", "2000",
                                          "--save", "", "--appendonly", "no"))
    for ip in NOEUDS.values():
        C.attendre(redis.Redis(host=ip).ping, 30, pas=0.1, quoi="démarrage d'un nœud")
    C.executer_dans("cluster-1", "redis-cli", "--cluster", "create", *(f"{ip}:6379" for ip in NOEUDS.values()),
                    "--cluster-yes")
    C.attendre(lambda: all(redis.Redis(host=ip, decode_responses=True).cluster("info")["cluster_state"] == "ok"
                           for ip in NOEUDS.values()), 30, pas=0.2, quoi="grappe prête")


def plages() -> dict[str, list[tuple[int, int]]]:
    r = redis.Redis(host=NOEUDS["cluster-1"], decode_responses=True)
    resultat = {}
    for debut, fin, primaire, *_ in r.execute_command("CLUSTER", "SLOTS"):
        ip = primaire[0]
        nom = next(n for n, a in NOEUDS.items() if a == ip)
        resultat.setdefault(nom, []).append((int(debut), int(fin)))
    return resultat


def proprietaire(slot: int, carte: dict) -> str:
    return next(nom for nom, intervalles in carte.items() if any(a <= slot <= b for a, b in intervalles))


def essayer(commandes: list[tuple], carte: dict, slot_de) -> str:
    """Rejoue l'opération sur le primaire du slot de sa première clé, comme le ferait un client de grappe."""
    premiere = cles_de(commandes)[0]
    r = redis.Redis(host=NOEUDS[proprietaire(slot_de(premiere), carte)], decode_responses=True)
    connexion = r.connection_pool.get_connection()
    erreurs = []
    try:
        for c in commandes:
            connexion.send_command(*c)
            try:
                reponse = connexion.read_response()
                if isinstance(reponse, list):
                    erreurs += [e for e in reponse if isinstance(e, Exception)]
            except redis.ResponseError as erreur:
                erreurs.append(erreur)
    finally:
        r.connection_pool.release(connexion)
        r.close()
    if not erreurs:
        return "exécutée"
    return "refusée : " + ", puis ".join(dict.fromkeys(nature(e) for e in erreurs))


def nature(erreur) -> str:
    """Le code d'erreur de Redis : redis-py retire « MOVED » du message, on le remet."""
    if isinstance(erreur, redis.exceptions.MovedError):
        return "MOVED"
    if isinstance(erreur, redis.exceptions.ExecAbortError) or "Transaction discarded" in str(erreur):
        return "EXECABORT"
    texte = str(erreur)
    if "hash to the same slot" in texte:
        return "CROSSSLOT"
    return texte.split()[0]


def executer() -> dict:
    A.titre(f"Étude D5. {TITRE}")
    monter()
    carte = plages()
    A.note("Grappe de trois primaires : " + " ; ".join(
        f"{nom} ({NOEUDS[nom]}) slots " + ", ".join(f"{a}-{b}" for a, b in sorted(i)) for nom, i in sorted(carte.items())))
    r = redis.Redis(host=NOEUDS["cluster-1"], decode_responses=True)

    def slot_de(cle: str) -> int:
        return int(r.execute_command("CLUSTER", "KEYSLOT", cle))

    A.sous_titre("a) Où vont les clés du projet")
    familles = []
    for famille, cle in FAMILLES.items():
        slot = slot_de(cle)
        familles.append({"famille": famille, "cle": cle, "slot": slot, "primaire": proprietaire(slot, carte)})
    A.tableau([[f["famille"], f["cle"], f["slot"], f["primaire"]] for f in familles],
              ["famille", "exemple de clé", "slot", "primaire"])
    A.note("slot = CRC16(clé) mod 16384, calculé par CLUSTER KEYSLOT.")

    A.sous_titre("b) Les opérations du projet qui touchent plusieurs clés")
    lignes = []
    for etiquetees in (False, True):
        for nom, commandes in operations(etiquetees).items():
            cles = cles_de(commandes)
            slots = {slot_de(c) for c in cles}
            noeuds = {proprietaire(s, carte) for s in slots}
            lignes.append({"nommage": "avec étiquette {…}" if etiquetees else "nommage actuel", "operation": nom,
                           "cles": len(cles), "slots": len(slots), "primaires": len(noeuds),
                           "resultat": essayer(commandes, carte, slot_de)})
    for nommage in ("nommage actuel", "avec étiquette {…}"):
        A.note(f"{nommage} :")
        A.tableau([[l["operation"], l["cles"], l["slots"], l["primaires"], l["resultat"]] for l in lignes
                   if l["nommage"] == nommage], ["opération", "clés", "slots", "primaires", "sur la grappe"])
    r.close()
    return {"tables": {"d5_familles": ecrire_csv("d5_familles", familles),
                       "d5_operations": ecrire_csv("d5_operations", lignes)},
            "figures": [], "familles": familles, "operations": lignes, "plages": carte}
