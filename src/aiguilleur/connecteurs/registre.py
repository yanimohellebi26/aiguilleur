"""Réglages des fournisseurs réels : lecture, inscription au catalogue, choix simulé ou réel.

Le fichier de réglages (TOML) décrit chaque fournisseur et ses modèles, avec leur tarif. La clé
n'y figure jamais : le fichier nomme seulement la variable d'environnement qui la porte. L'adresse
d'un fournisseur peut être remplacée par `AIGUILLEUR_ADRESSE_<FOURNISSEUR>` (un faux serveur local
pour les tests et les démonstrations).
"""

from __future__ import annotations

import os
import re
import time
import tomllib
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..cassandra_db import catalogue as catalogue_c
from ..config import RACINE, charger_fichier_env
from ..connexions import Contexte
from ..domaine import TACHES, Modele, Tarif, maintenant
from ..redis_db import fournisseurs as sante
from ..services import administration
from ..simulation.fournisseurs import ErreurFournisseur, FournisseursSimules, ResultatFournisseur
from .http import PROTOCOLES, Connecteur, ReglageFournisseur

VARIABLE = "AIGUILLEUR_CONNECTEURS"


class ReglagesInvalides(ValueError):
    """Le fichier de réglages est incomplet ou mal formé ; le message dit quoi corriger."""


def variable_d_adresse(fournisseur_id: str) -> str:
    return "AIGUILLEUR_ADRESSE_" + re.sub(r"[^A-Z0-9]", "_", fournisseur_id.upper())


def _prix(valeur, ou: str, obligatoire: bool = True) -> Decimal | None:
    if not obligatoire and valeur in (None, ""):
        return None
    try:
        prix = Decimal(str(valeur))
    except (InvalidOperation, ValueError):
        raise ReglagesInvalides(f"{ou} : tarif manquant ou illisible ({valeur!r}) ; indiquez le prix en euros "
                                "par million de tokens, d'après la grille publique du fournisseur") from None
    if prix < 0:
        raise ReglagesInvalides(f"{ou} : tarif négatif")
    return prix


def lire(fichier: Path | str, tarifs_obligatoires: bool = True) -> list[tuple[ReglageFournisseur, list[Modele]]]:
    """Les fournisseurs du fichier et leurs modèles, prêts pour le catalogue.

    `tarifs_obligatoires=False` : pour un simple inventaire, un tarif absent est laissé à None.
    """
    chemin = Path(fichier)
    if not chemin.is_absolute():
        chemin = RACINE / chemin
    with chemin.open("rb") as f:
        donnees = tomllib.load(f)
    resultat = []
    for i, f in enumerate(donnees.get("fournisseur", []), start=1):
        ou = f"fournisseur n° {i}"
        try:
            fid, protocole = f["id"], f["protocole"]
            adresse, variable_cle = f["adresse"], f["variable_cle"]
        except KeyError as manque:
            raise ReglagesInvalides(f"{ou} : champ {manque} manquant") from None
        if protocole not in PROTOCOLES:
            raise ReglagesInvalides(f"{fid} : protocole « {protocole} » inconnu (choix : {', '.join(PROTOCOLES)})")
        adresse = os.environ.get(variable_d_adresse(fid), "").strip() or adresse
        modeles, noms_api = [], {}
        for j, d in enumerate(f.get("modele", []), start=1):
            ou_m = f"{fid}, modèle n° {j}"
            if "id" not in d:
                raise ReglagesInvalides(f"{ou_m} : champ 'id' manquant")
            taches = set(d.get("taches", ["dialogue"]))
            inconnues = taches - set(TACHES)
            if inconnues:
                raise ReglagesInvalides(f"{d['id']} : tâche(s) inconnue(s) {sorted(inconnues)} (choix : {', '.join(TACHES)})")
            tarif = Tarif(_prix(d.get("prix_entree"), f"{d['id']}, prix_entree", tarifs_obligatoires),
                          _prix(d.get("prix_sortie"), f"{d['id']}, prix_sortie", tarifs_obligatoires))
            modeles.append(Modele(
                modele_id=d["id"], fournisseur_id=fid, nom=d.get("nom", d["id"]), version=str(d.get("version", "")),
                statut="actif", taches=taches, fenetre_contexte=int(d.get("fenetre_contexte", 128_000)),
                sortie_max=int(d.get("sortie_max", 8192)), qualite=int(d.get("qualite", 50)), tarif=tarif,
                secours=list(d.get("secours", [])), ajoute_le=maintenant()))
            noms_api[d["id"]] = d.get("nom_api", d["id"])
        reglage = ReglageFournisseur(fid, f.get("nom", fid), protocole, adresse, variable_cle, f.get("region", ""),
                                     f.get("site", ""), float(f.get("delai", 60)), noms_api,
                                     f.get("champ_sortie", "max_tokens"), bool(f.get("envoyer_temperature", True)))
        resultat.append((reglage, modeles))
    if not resultat:
        raise ReglagesInvalides(f"{chemin.name} : aucun fournisseur ([[fournisseur]])")
    return resultat


def connecteurs(fichier: Path | str | None = None) -> dict[str, Connecteur]:
    """Les connecteurs actifs, par fournisseur.

    Sans fichier désigné (ni argument ni `AIGUILLEUR_CONNECTEURS`), aucun : tout reste simulé. La clé
    de chaque fournisseur est lue dans la variable que nomme le fichier ; absente, le connecteur
    existe mais chaque appel échoue avec « clé absente ».
    """
    charger_fichier_env()
    fichier = fichier or os.environ.get(VARIABLE, "").strip()
    if not fichier or fichier == "aucun":
        return {}
    return {reglage.fournisseur_id: Connecteur(reglage, os.environ.get(reglage.variable_cle, "").strip())
            for reglage, _ in lire(fichier)}


def inscrire(ctx: Contexte, fichier: Path | str, applications: tuple[str, ...] = ()) -> dict:
    """Inscrit les fournisseurs et modèles du fichier au catalogue (Cassandra, puis Redis).

    Les applications nommées reçoivent le droit d'utiliser ces modèles. Peut être relancé : une
    inscription réécrit les mêmes lignes.
    """
    bilan = {"fournisseurs": 0, "modeles": 0, "applications": 0}
    nouveaux = set()
    for reglage, modeles in lire(fichier):
        catalogue_c.inserer_fournisseur(ctx.db, {"fournisseur_id": reglage.fournisseur_id, "nom": reglage.nom,
                                                 "region": reglage.region, "statut": "actif", "site": reglage.site})
        bilan["fournisseurs"] += 1
        for m in modeles:
            administration.ajouter_modele(ctx, m)
            nouveaux.add(m.modele_id)
            bilan["modeles"] += 1
    for app_id in applications:
        administration.modifier_application(ctx, app_id, autoriser=nouveaux)
        bilan["applications"] += 1
    return bilan


class FournisseursMixtes(FournisseursSimules):
    """Réel pour les fournisseurs qui ont un connecteur, simulé pour les autres.

    Le temps passé à attendre un fournisseur réel s'ajoute à `attente_cumulee` : la passerelle le
    retranche de sa propre durée, qui reste ainsi celle des contrôles et des deux bases.
    """

    def __init__(self, ctx: Contexte, connecteurs_: dict[str, Connecteur] | None = None,
                 attendre: bool = False, acceleration: float = 20.0):
        super().__init__(ctx, attendre, acceleration)
        self.connecteurs = connecteurs(None) if connecteurs_ is None else connecteurs_

    def nature(self, m: Modele) -> str:
        return "réel" if m.fournisseur_id in self.connecteurs else "simulé"

    def appeler(self, m: Modele, prompt: str, sortie_max: int, temperature: float,
                tokens_contexte: int = 0, messages: list[dict] | None = None) -> ResultatFournisseur:
        connecteur = self.connecteurs.get(m.fournisseur_id)
        if connecteur is None:
            return super().appeler(m, prompt, sortie_max, temperature, tokens_contexte, messages)
        self.appels += 1
        if sante.en_panne(self.ctx.r, self.ctx.cles, m.fournisseur_id):      # la panne simulée vaut aussi ici
            raise ErreurFournisseur(f"503 : {m.fournisseur_id} ne répond pas (panne simulée)")
        debut = time.perf_counter()
        try:
            return connecteur.appeler(m, prompt, sortie_max, temperature, tokens_contexte, messages)
        finally:
            self.attente_cumulee += time.perf_counter() - debut
