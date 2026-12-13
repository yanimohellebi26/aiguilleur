"""Catalogue côté Redis : la fiche de chaque modèle (HASH) et les index qui servent la recherche.

    fiche            HASH  …:modele:<id>                       tous les champs, modifiables un par un
    index simples    SET   …:idx:modeles:tache:<tâche>         identifiants des modèles sachant faire la tâche
                     SET   …:idx:modeles:fournisseur:<id>
                     SET   …:idx:modeles:statut:<statut>
    index triés      ZSET  …:idx:modeles:prix                  score = prix mixte (euros par million de tokens)
                     ZSET  …:idx:modeles:contexte              score = fenêtre de contexte
                     ZSET  …:idx:modeles:qualite               score = indice de qualité
    index combiné    ZSET  …:idx:modeles:actifs:<tâche>:prix   modèles actifs d'une tâche, triés par prix

Un HASH seul ne permet pas de retrouver « les modèles actifs sachant coder » : il faudrait lire
toutes les fiches. Les index sont donc tenus par l'application, à chaque écriture d'une fiche.
"""

from __future__ import annotations

from dataclasses import dataclass

import redis

from ..domaine import Modele
from .cles import Cles
from .commandes import zrange_decroissant


# --- écriture de la fiche et des index -----------------------------------------------------------

def retirer_des_index(t, cles: Cles, fiche: dict, complet: bool = False) -> None:
    """Met en file le retrait d'un modèle des index où son ancienne fiche l'avait inscrit."""
    identifiant = fiche["modele_id"]
    for tache in filter(None, fiche.get("taches", "").split(",")):
        t.srem(cles.idx_tache(tache), identifiant)
        t.zrem(cles.idx_combine(tache), identifiant)
    t.srem(cles.idx_fournisseur(fiche["fournisseur_id"]), identifiant)
    t.srem(cles.idx_statut(fiche["statut"]), identifiant)
    if complet:
        t.zrem(cles.idx_prix(), identifiant)
        t.zrem(cles.idx_contexte(), identifiant)
        t.zrem(cles.idx_qualite(), identifiant)


def inscrire_dans_les_index(t, cles: Cles, m: Modele) -> None:
    prix = float(m.prix_mixte)
    for tache in m.taches:
        t.sadd(cles.idx_tache(tache), m.modele_id)
        if m.statut == "actif":
            t.zadd(cles.idx_combine(tache), {m.modele_id: prix})
    t.sadd(cles.idx_fournisseur(m.fournisseur_id), m.modele_id)
    t.sadd(cles.idx_statut(m.statut), m.modele_id)
    t.zadd(cles.idx_prix(), {m.modele_id: prix})
    t.zadd(cles.idx_contexte(), {m.modele_id: m.fenetre_contexte})
    t.zadd(cles.idx_qualite(), {m.modele_id: m.qualite})


STATUTS = ("actif", "inactif")


def cles_des_index(cles: Cles, taches: set[str], fournisseurs: set[str]) -> list[str]:
    """Toutes les clés d'index du catalogue : les trois index triés d'abord, puis les index simples et combinés."""
    noms = [cles.idx_prix(), cles.idx_contexte(), cles.idx_qualite()]
    noms += [cles.idx_statut(s) for s in STATUTS]
    noms += [cles.idx_fournisseur(f) for f in sorted(fournisseurs)]
    for tache in sorted(taches):
        noms += [cles.idx_tache(tache), cles.idx_combine(tache)]
    return noms


def remplacer_tout(r: redis.Redis, cles: Cles, modeles: list[Modele], taches: set[str], fournisseurs: set[str]) -> int:
    """Remplace d'un coup toutes les fiches et tous les index. Renvoie le nombre de clés supprimées.

    Suppression et réécriture partent dans une seule transaction : un lecteur voit l'ancien
    catalogue ou le nouveau, jamais un catalogue vide ou à moitié reconstruit.
    """
    anciens = set(r.zrange(cles.idx_prix(), 0, -1))
    taches, fournisseurs = set(taches), set(fournisseurs)
    for ancien in anciens:                      # les anciennes fiches peuvent citer d'autres tâches ou fournisseurs
        tache_s, fournisseur = lire_champs(r, cles, ancien, "taches", "fournisseur_id")
        taches |= set(filter(None, (tache_s or "").split(",")))
        if fournisseur:
            fournisseurs.add(fournisseur)
    a_supprimer = [cles.modele(i) for i in anciens | {m.modele_id for m in modeles}]
    a_supprimer += cles_des_index(cles, taches | {t for m in modeles for t in m.taches},
                                  fournisseurs | {m.fournisseur_id for m in modeles})
    with r.pipeline() as t:
        t.delete(*a_supprimer)
        for m in modeles:
            t.hset(cles.modele(m.modele_id), mapping=m.en_fiche())
            inscrire_dans_les_index(t, cles, m)
        t.execute()
    return len(a_supprimer)


def projeter(r: redis.Redis, cles: Cles, m: Modele) -> int:
    """Écrit la fiche d'un modèle et met à jour tous ses index en une seule transaction.

    WATCH surveille la fiche : si un autre client la modifie entre notre lecture de l'ancienne
    version et EXEC, la transaction est abandonnée et l'on recommence. Sans cela, deux mises à
    jour simultanées pourraient laisser le modèle inscrit dans un index périmé.
    Renvoie le nombre de tentatives.
    """
    cle_fiche = cles.modele(m.modele_id)
    with r.pipeline() as t:
        tentatives = 0
        while True:
            tentatives += 1
            try:
                t.watch(cle_fiche)
                ancienne = t.hgetall(cle_fiche)            # exécutée tout de suite : on est avant MULTI
                t.multi()
                if ancienne:
                    retirer_des_index(t, cles, ancienne)
                t.hset(cle_fiche, mapping=m.en_fiche())
                inscrire_dans_les_index(t, cles, m)
                t.execute()
                return tentatives
            except redis.WatchError:
                continue


def retirer(r: redis.Redis, cles: Cles, modele_id: str) -> bool:
    """Supprime la fiche d'un modèle et le retire de tous les index."""
    cle_fiche = cles.modele(modele_id)
    with r.pipeline() as t:
        while True:
            try:
                t.watch(cle_fiche)
                ancienne = t.hgetall(cle_fiche)
                if not ancienne:
                    t.unwatch()
                    return False
                t.multi()
                retirer_des_index(t, cles, ancienne, complet=True)
                t.delete(cle_fiche)
                t.execute()
                return True
            except redis.WatchError:
                continue


def modifier_fiche_seule(r: redis.Redis, cles: Cles, modele_id: str, champs: dict[str, str]) -> None:
    """Modifie des champs de la fiche SANS toucher aux index.

    N'existe que pour montrer l'incohérence que cela produit (scénarios et expériences) ; le code
    métier passe toujours par `projeter`.
    """
    r.hset(cles.modele(modele_id), mapping=champs)


# --- lectures directes --------------------------------------------------------------------------

def lire_fiche(r: redis.Redis, cles: Cles, modele_id: str) -> dict:
    """La fiche entière (HGETALL) ; dictionnaire vide si le modèle n'est pas dans Redis."""
    return r.hgetall(cles.modele(modele_id))


def lire_champs(r: redis.Redis, cles: Cles, modele_id: str, *champs: str) -> list:
    """Quelques champs seulement (HMGET) : inutile de rapatrier toute la fiche pour un statut."""
    return r.hmget(cles.modele(modele_id), champs)


def lire_modele(r: redis.Redis, cles: Cles, modele_id: str) -> Modele | None:
    fiche = lire_fiche(r, cles, modele_id)
    return Modele.depuis_fiche(fiche) if fiche else None


def nombre_de_modeles(r: redis.Redis, cles: Cles) -> int:
    return r.zcard(cles.idx_prix())


# --- opérations ensemblistes sur les index simples ----------------------------------------------

def sachant_tout_faire(r: redis.Redis, cles: Cles, taches: list[str]) -> set[str]:
    """Modèles qui prennent en charge toutes les tâches citées : intersection (SINTER)."""
    return r.sinter([cles.idx_tache(t) for t in taches])


def sachant_faire_au_moins(r: redis.Redis, cles: Cles, taches: list[str]) -> set[str]:
    """Modèles qui prennent en charge au moins une des tâches citées : union (SUNION)."""
    return r.sunion([cles.idx_tache(t) for t in taches])


def autorises_indisponibles(r: redis.Redis, cles: Cles, app_id: str) -> set[str]:
    """Modèles autorisés pour une application mais qui ne sont plus actifs : différence (SDIFF)."""
    return r.sdiff([cles.app_modeles(app_id), cles.idx_statut("actif")])


# --- recherche multicritère ---------------------------------------------------------------------

@dataclass
class Criteres:
    taches: tuple[str, ...] = ()            # le modèle doit savoir faire toutes ces tâches
    une_tache_parmi: tuple[str, ...] = ()   # … et au moins une de celles-ci
    fournisseur: str | None = None
    statut: str | None = "actif"
    prix_min: float | None = None           # prix mixte, euros par million de tokens
    prix_max: float | None = None
    contexte_min: int | None = None
    qualite_min: int | None = None
    autorises_pour: str | None = None       # identifiant d'application : restreint à ses modèles autorisés
    tri: str = "prix"                       # 'prix' croissant | 'qualite' décroissante | 'contexte' décroissant
    limite: int = 10


def rechercher(r: redis.Redis, cles: Cles, c: Criteres) -> list[tuple[str, float]]:
    """Recherche multicritère par intersection d'index, sans lire aucune fiche.

    1. chaque critère d'égalité désigne un SET d'identifiants ;
    2. chaque critère de plage est matérialisé par ZRANGESTORE … BYSCORE dans un ZSET temporaire ;
    3. ZINTERSTORE intersecte le tout ; WEIGHTS met un poids 1 sur l'index du tri et 0 sur les
       autres, de sorte que le score du résultat est la valeur de tri (prix, qualité ou contexte) ;
    4. ZRANGE (avec REV pour un tri décroissant) lit les premiers résultats ; UNLINK supprime les clés temporaires.

    Le tout part en une transaction MULTI/EXEC : un seul aller-retour, et aucune mise à jour du
    catalogue ne peut s'intercaler entre deux commandes de la recherche.
    Renvoie une liste de (identifiant du modèle, valeur de tri).
    """
    index_tries = {"prix": cles.idx_prix(), "qualite": cles.idx_qualite(), "contexte": cles.idx_contexte()}
    poids: dict[str, float] = {}
    temporaires: list[str] = []
    with r.pipeline() as t:
        for tache in c.taches:
            poids[cles.idx_tache(tache)] = 0
        if c.une_tache_parmi:
            union = cles.tmp("union")
            t.sunionstore(union, [cles.idx_tache(x) for x in c.une_tache_parmi])
            poids[union] = 0
            temporaires.append(union)
        if c.fournisseur:
            poids[cles.idx_fournisseur(c.fournisseur)] = 0
        if c.statut:
            poids[cles.idx_statut(c.statut)] = 0
        if c.autorises_pour:
            poids[cles.app_modeles(c.autorises_pour)] = 0

        plages = {
            "prix": (c.prix_min, c.prix_max) if (c.prix_min is not None or c.prix_max is not None) else None,
            "contexte": (c.contexte_min, None) if c.contexte_min is not None else None,
            "qualite": (c.qualite_min, None) if c.qualite_min is not None else None,
        }
        for nom, plage in plages.items():
            if plage is None:
                continue
            bas, haut = plage
            temporaire = cles.tmp(nom)
            t.zrangestore(temporaire, index_tries[nom], "-inf" if bas is None else bas,
                          "+inf" if haut is None else haut, byscore=True)
            poids[temporaire] = 1 if nom == c.tri else 0
            temporaires.append(temporaire)
        if plages[c.tri] is None:              # pas de plage sur le critère de tri : on prend l'index entier
            poids[index_tries[c.tri]] = 1

        resultat = cles.tmp("resultat")
        temporaires.append(resultat)
        t.zinterstore(resultat, poids, aggregate="SUM")
        for temporaire in temporaires:
            t.expire(temporaire, 30)           # filet de sécurité si le client s'arrête avant UNLINK
        if c.tri == "prix":
            t.zrange(resultat, 0, c.limite - 1, withscores=True)          # du moins cher au plus cher
        else:
            zrange_decroissant(t, resultat, 0, c.limite - 1)                # meilleure qualité, plus grand contexte d'abord
        t.unlink(*temporaires)
        reponses = t.execute()
    return reponses[-2]


def moins_chers_pour(r: redis.Redis, cles: Cles, tache: str, n: int = 1,
                     prix_max: float | None = None) -> list[tuple[str, float]]:
    """Les modèles actifs les moins chers pour une tâche : une seule commande sur l'index combiné."""
    if prix_max is None:
        return r.zrange(cles.idx_combine(tache), 0, n - 1, withscores=True)
    return r.zrange(cles.idx_combine(tache), "-inf", prix_max, byscore=True, offset=0, num=n, withscores=True)
