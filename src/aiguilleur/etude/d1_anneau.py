"""Étude D1 — L'anneau de tokens et le placement des données du projet.

Questions
    Comment les partitions du projet se répartissent-elles entre les nœuds d'une grappe ? Quels nœuds
    gardent les copies d'une partition, selon le facteur de réplication ? Le choix de la clé de partition
    change-t-il l'équilibre de la charge ?

Protocole
    Grappe de trois nœuds A, B, C (16 tokens chacun), keyspace à trois répliques, petit jeu de données.
    a) L'anneau : tokens annoncés par chaque nœud (tables système `local` et `peers`) et part de
       l'anneau dont chacun est responsable.
    b) Six partitions du journal : `token(app_id, jour)` calculé par Cassandra, puis nœud responsable et
       répliques retrouvés en parcourant l'anneau à la main (règle du cours) ; le résultat est comparé au
       placement que le pilote calcule de son côté pour un keyspace à deux répliques.
    c) Part des appels dont chaque nœud est responsable, selon la clé de partition : celles du projet,
       et la variante sans le jour étudiée dans l'expérience 6.

Limites
    Les trois nœuds sont sur une même machine et dans un seul rack : le placement suit donc l'ordre de
    l'anneau, sans la diversité de racks ni de datacenters que NetworkTopologyStrategy apporte en
    production. Avec trois répliques sur trois nœuds, chaque nœud détient toutes les données : la
    répartition du point c) décrit le nœud responsable (première réplique), c'est-à-dire la charge telle
    qu'elle se répartirait sur une grappe plus grande que le facteur de réplication.
"""

from __future__ import annotations

import bisect
from collections import Counter, defaultdict

from cassandra.metadata import Murmur3Token

from .. import affichage as A
from ..experiences import figures as F
from ..experiences.mesures import ecrire_csv, milliers
from . import grappe as G

TITRE = "Anneau, tokens et placement"
ESPACE = 2 ** 64                       # Murmur3 : tokens de −2⁶³ à 2⁶³ − 1
RF2 = "aiguilleur_etude_rf2"


def lire_anneau(db) -> list[tuple[int, str]]:
    """Les tokens de la grappe, triés, chacun avec la lettre du nœud qui le porte."""
    local = db.session.execute("SELECT broadcast_address, tokens FROM system.local").one()
    anneau = [(int(t), G.lettre(str(local.broadcast_address))) for t in local.tokens]
    for pair in db.session.execute("SELECT peer, tokens FROM system.peers"):
        anneau += [(int(t), G.lettre(str(pair.peer))) for t in pair.tokens]
    return sorted(anneau)


def parts(anneau: list[tuple[int, str]]) -> dict[str, float]:
    """Part de l'anneau dont chaque nœud est responsable : un token ferme la plage ouverte par le précédent."""
    total = defaultdict(int)
    for i, (token, noeud) in enumerate(anneau):
        precedent = anneau[i - 1][0]
        total[noeud] += (token - precedent) % ESPACE
    return {noeud: total[noeud] / ESPACE for noeud in sorted(total)}


def repliques(anneau: list[tuple[int, str]], token: int, facteur: int) -> list[str]:
    """Règle du cours : partir du nœud responsable du token, puis suivre l'anneau jusqu'à avoir assez de nœuds distincts."""
    depart = bisect.bisect_left(anneau, (token, ""))
    choisis: list[str] = []
    for i in range(len(anneau)):
        noeud = anneau[(depart + i) % len(anneau)][1]
        if noeud not in choisis:
            choisis.append(noeud)
        if len(choisis) == facteur:
            break
    return choisis


def partitions_du_journal(db) -> dict[tuple, dict]:
    """Pour chaque partition de appels_par_application_jour : son token et son nombre d'appels."""
    partitions: dict[tuple, dict] = {}
    for ligne in db.session.execute(
            "SELECT app_id, jour, token(app_id, jour) AS jeton FROM appels_par_application_jour"):
        p = partitions.setdefault((ligne.app_id, str(ligne.jour)), {"token": ligne.jeton, "appels": 0})
        p["appels"] += 1
    return partitions


def repartition(anneau, jetons_et_poids: list[tuple[int, int]]) -> dict[str, float]:
    """Part du poids total dont chaque nœud est responsable."""
    poids = Counter()
    for token, n in jetons_et_poids:
        poids[repliques(anneau, token, 1)[0]] += n
    total = sum(poids.values()) or 1
    return {noeud: poids[noeud] / total for noeud in "ABC"}


def executer() -> dict:
    A.titre(f"Étude D1. {TITRE}")
    G.demarrer(journal=A.note)
    G.charger_le_jeu(journal=A.note)
    db = G.ouvrir_sur("cassandra-1", G.KEYSPACE, delai=60)
    try:
        # --- a) l'anneau ---------------------------------------------------------------------------
        A.sous_titre("a) L'anneau : trois nœuds, seize tokens chacun")
        anneau = lire_anneau(db)
        part = parts(anneau)
        compte = Counter(noeud for _, noeud in anneau)
        A.tableau([[f"nœud {n}", next(ip for nom, ip in G.NOEUDS.items() if G.LETTRES[nom] == n), compte[n],
                    f"{F.fr(part[n] * 100, 1)} %"] for n in "ABC"],
                  ["nœud", "adresse", "tokens", "part de l'anneau"])
        A.note("Extrait de l'anneau, dans l'ordre des tokens : les plages des trois nœuds s'entremêlent (vnodes).")
        A.tableau([[f"{token:>21,}".replace(",", " "), f"nœud {noeud}",
                    f"{F.fr((token - anneau[i - 1][0]) % ESPACE / ESPACE * 100, 2)} %"]
                   for i, (token, noeud) in list(enumerate(anneau))[:8]],
                  ["token (fin de plage)", "responsable", "taille de la plage"])
        A.note(f"{len(anneau)} plages en tout ; un token ferme la plage ouverte par le token précédent.")

        # --- b) placement de quelques partitions ---------------------------------------------------
        A.sous_titre("b) Où vont six partitions du journal (appels_par_application_jour)")
        A.requete("Cassandra", "SELECT app_id, jour, token(app_id, jour) FROM appels_par_application_jour")
        partitions = partitions_du_journal(db)
        db.executer_brut(f"CREATE KEYSPACE IF NOT EXISTS {RF2} WITH replication = "
                         "{'class': 'SimpleStrategy', 'replication_factor': 2}")
        db.cluster.refresh_schema_metadata()
        carte = db.cluster.metadata.token_map
        exemples, identiques, compares = [], 0, 0
        for (app, jour), p in sorted(partitions.items(), key=lambda e: (-e[1]["appels"], e[0])):
            a_la_main = repliques(anneau, p["token"], 2)
            par_le_pilote = [G.lettre(str(h.address)) for h in carte.get_replicas(RF2, Murmur3Token(p["token"]))]
            compares += 1
            identiques += a_la_main == par_le_pilote
            if len(exemples) < 6:
                exemples.append([app, jour, f"{p['token']:,}".replace(",", " "), p["appels"],
                                 repliques(anneau, p["token"], 1)[0], " ".join(a_la_main),
                                 " ".join(repliques(anneau, p["token"], 3))])
        A.tableau(exemples, ["app_id", "jour", "token(app_id, jour)", "appels", "RF = 1", "RF = 2", "RF = 3"])
        A.note("RF = 1, 2, 3 : nœuds qui gardent la partition, le nœud responsable en premier, obtenus en "
               "parcourant l'anneau à la main.")
        A.note(f"Vérification : pour les {compares} partitions du journal, le parcours à la main donne le même "
               f"placement que le pilote (keyspace à deux répliques) dans {identiques} cas sur {compares}.")
        db.executer_brut(f"DROP KEYSPACE IF EXISTS {RF2}")

        # --- c) répartition selon la clé de partition ----------------------------------------------
        A.sous_titre("c) Part des appels dont chaque nœud est responsable, selon la clé de partition")
        total = sum(p["appels"] for p in partitions.values())
        par_application = Counter()
        for (app, _), p in partitions.items():
            par_application[app] += p["appels"]
        cles = {}
        cles["(app_id, jour)"] = ("appels_par_application_jour",
                                  [(p["token"], p["appels"]) for p in partitions.values()])
        modele_jour = Counter()
        for ligne in db.session.execute("SELECT token(modele_id, jour) AS jeton FROM appels_par_modele_jour"):
            modele_jour[ligne.jeton] += 1
        cles["(modele_id, jour)"] = ("appels_par_modele_jour", list(modele_jour.items()))
        equipe_de, jeton_app = {}, {}
        for ligne in db.session.execute("SELECT app_id, equipe_id, token(app_id) AS jeton FROM applications"):
            equipe_de[ligne.app_id], jeton_app[ligne.app_id] = ligne.equipe_id, ligne.jeton
        cles["(app_id)"] = ("variante sans le jour (E6)",
                            [(jeton_app[app], n) for app, n in par_application.items()])
        par_equipe, jeton_equipe = Counter(), {}
        for ligne in db.session.execute("SELECT equipe_id, mois, token(equipe_id, mois) AS jeton FROM usage_par_equipe_mois"):
            jeton_equipe[ligne.equipe_id] = ligne.jeton
        for app, n in par_application.items():
            par_equipe[equipe_de[app]] += n
        cles["(equipe_id, mois)"] = ("usage_par_equipe_mois",
                                     [(jeton_equipe[e], n) for e, n in par_equipe.items() if e in jeton_equipe])
        lignes, tableau = [], []
        for cle, (table, jetons) in cles.items():
            r = repartition(anneau, jetons)
            ecart = max(r[n] - part[n] for n in "ABC")
            lignes.append({"cle_de_partition": cle, "table": table, "partitions": len(jetons),
                           **{f"part_{n}_pct": round(r[n] * 100, 1) for n in "ABC"},
                           "ecart_max_points": round(ecart * 100, 1)})
            tableau.append([cle, table, len(jetons)] + [f"{F.fr(r[n] * 100, 1)} %" for n in "ABC"]
                           + [f"+{F.fr(ecart * 100, 1)} pt"])
        tableau.append(["part de l'anneau", "—", "—"] + [f"{F.fr(part[n] * 100, 1)} %" for n in "ABC"] + ["—"])
        A.tableau(tableau, ["clé de partition", "table", "partitions", "nœud A", "nœud B", "nœud C", "écart"])
        A.note(f"Part des {milliers(total)} appels dont chaque nœud est responsable (première réplique) · écart : "
               "plus grand dépassement d'un nœud par rapport à sa part de l'anneau, en points.")
    finally:
        db.fermer()

    fig, ax = F.figure("Nœud responsable des appels, selon la clé de partition",
                       f"Part des {milliers(total)} appels du petit jeu revenant à chaque nœud (%) ; trait gris : un tiers",
                       hauteur=3.4, marges=(0.05, 0.14, 0.90, 0.57))
    noms = [f"{l['cle_de_partition']} · {l['partitions']} partitions" for l in lignes]
    F.points_par_ligne(ax, noms, {f"nœud {n}": [l[f"part_{n}_pct"] for l in lignes] for n in "ABC"})
    ax.axvline(100 / 3, color=F.ENCRE_2, linewidth=0.9, zorder=1)
    ax.set_xlim(0, 62)
    ax.set_xlabel("part des appels dont le nœud est responsable (%)", fontsize=8.5)
    F.axes_francais(ax, y=False)
    figure_1 = F.enregistrer(fig, "d1_repartition_selon_la_cle")

    anneau_csv = [{"token": token, "noeud": noeud} for token, noeud in anneau]
    return {"tables": {"d1_anneau": ecrire_csv("d1_anneau", anneau_csv),
                       "d1_repartition": ecrire_csv("d1_repartition", lignes)},
            "figures": [figure_1], "parts": part, "repartition": lignes, "exemples": exemples}
