"""Chargement du jeu de données dans Cassandra, puis consolidation de l'usage.

Redis n'est pas chargé ici : il est peuplé ensuite à partir de Cassandra (`./aiguilleur redis initialiser`),
exactement comme il le serait après un redémarrage à vide.
"""

from __future__ import annotations

import csv
import json
import time
import uuid
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from ..cassandra_db import catalogue, comptes, journal
from ..connexions import Contexte
from ..domaine import Appel, Modele, instant_de, maintenant
from ..services.consolidation import consolider_jour


def lire_json(dossier: Path, nom: str) -> list[dict]:
    return json.loads((dossier / nom).read_text(encoding="utf-8"))


def lire_csv(dossier: Path, nom: str) -> list[dict]:
    with (dossier / nom).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def appel_depuis_csv(l: dict) -> Appel:
    parametres = {"temperature": l["temperature"], "sortie_max": l["sortie_max"], "tokens_contexte": l["tokens_contexte"]}
    return Appel(
        appel_id=uuid.UUID(l["appel_id"]), app_id=l["app_id"], equipe_id=l["equipe_id"], statut=l["statut"],
        tache=l["tache"], modele_demande=l["modele_demande"], modele_servi=l["modele_servi"] or None,
        fournisseur_id=l["fournisseur_id"] or None, tokens_entree=int(l["tokens_entree"]),
        tokens_sortie=int(l["tokens_sortie"]), cout=Decimal(l["cout"]), cout_estime=Decimal(l["cout"]),
        latence_ms=int(l["latence_ms"]), parametres=parametres, essais=[e for e in l["essais"].split("|") if e],
        erreur=l["erreur"] or None, prompt=l["prompt"], session_id=uuid.UUID(l["session_id"]) if l["session_id"] else None,
        etape=int(l["etape"]) if l["etape"] else None, acteur=l["acteur"] or None,
    )


def charger(ctx: Contexte, dossier: Path, journal_=print) -> dict:
    """Insère tout le jeu de données. Renvoie le nombre de lignes écrites par table."""
    db, debut, bilan = ctx.db, time.perf_counter(), {}

    # --- catalogue -----------------------------------------------------------------------------
    fournisseurs = lire_json(dossier, "fournisseurs.json")
    for fournisseur in fournisseurs:
        catalogue.inserer_fournisseur(db, fournisseur)                    # INSERT … JSON
    fiches = lire_json(dossier, "modeles.json")
    for fiche in fiches:
        m = Modele.depuis_fiche(fiche)
        m.ajoute_le = datetime.fromisoformat(fiche["ajoute_le"])
        catalogue.enregistrer_modele(db, m)                               # deux tables
    bilan["fournisseurs"], bilan["modeles"], bilan["modeles_par_fournisseur"] = len(fournisseurs), len(fiches), len(fiches)
    journal_(f"  catalogue        {len(fournisseurs)} fournisseurs, {len(fiches)} modèles")

    # --- équipes, applications, clés -----------------------------------------------------------
    equipes, applications, cles = (lire_json(dossier, n) for n in ("equipes.json", "applications.json", "cles.json"))
    for e in equipes:
        comptes.enregistrer_equipe(db, e["equipe_id"], e["nom"], e["responsable"], Decimal(e["budget_mensuel"]),
                                   datetime.fromisoformat(e["creee_le"]))
    for a in applications:
        comptes.creer_application(db, a["app_id"], a["equipe_id"], a["nom"], a["type"], a["quota_par_minute"],
                                  set(a["modeles_autorises"]), a["preferences"], set(a["etiquettes"]),
                                  datetime.fromisoformat(a["creee_le"]))
    for c in cles:
        comptes.enregistrer_cle(db, c["empreinte"], c["app_id"], c["equipe_id"], c["libelle"],
                                datetime.fromisoformat(c["creee_le"]))
        if c["statut"] == "revoquee":
            comptes.revoquer_cle(db, c["empreinte"], datetime.fromisoformat(c["revoquee_le"]))
    bilan["equipes"], bilan["applications"], bilan["applications_par_equipe"], bilan["cles_api"] = (
        len(equipes), len(applications), len(applications), len(cles))
    journal_(f"  comptes          {len(equipes)} équipes, {len(applications)} applications, {len(cles)} clés")

    # --- journal des appels : la même ligne, écrite dans chaque table qui la sert --------------
    appels = [appel_depuis_csv(l) for l in lire_csv(dossier, "appels.csv")]
    bilan["appels_par_application_jour"] = db.executer_en_nombre(
        journal.INSERER_PAR_APPLICATION, [journal.parametres_par_application(a) for a in appels])
    bilan["appels_par_modele_jour"] = db.executer_en_nombre(
        journal.INSERER_PAR_MODELE, [journal.parametres_par_modele(a) for a in appels if a.modele])
    bilan["appels_par_session"] = db.executer_en_nombre(
        journal.INSERER_PAR_SESSION, [journal.parametres_par_session(a) for a in appels if a.session_id])
    bilan["appels_par_id"] = db.executer_en_nombre(journal.CLORE_APPEL, [journal.parametres_par_id(a) for a in appels])
    # Le texte des prompts ne vit qu'un temps : un appel plus ancien que la durée de conservation
    # est chargé sans son texte, les autres avec la durée de vie qui leur reste.
    instant, textes = maintenant(), []
    for a in appels:
        reste = int(ctx.config.ttl_prompt - (instant - a.instant).total_seconds())
        if reste > 60:
            textes.append([reste, a.prompt, None, a.appel_id])
    bilan["textes_avec_duree_de_vie"] = db.executer_en_nombre(journal.ECRIRE_TEXTES, textes)
    journal_(f"  journal          {len(appels)} appels, dont {len(textes)} avec le texte du prompt (moins de "
             f"{ctx.config.ttl_prompt // 86400} jours)")

    # --- résumés de session, recalculés à partir des appels ------------------------------------
    objets = {s["session_id"]: s for s in lire_csv(dossier, "sessions.csv")}
    cumuls: dict[uuid.UUID, dict] = defaultdict(lambda: {"etapes": 0, "tokens": 0, "cout": Decimal(0), "dernier": None, "app": None})
    for a in appels:
        if a.session_id:
            c = cumuls[a.session_id]
            c["etapes"] += 1
            c["tokens"] += a.tokens_entree + a.tokens_sortie
            c["cout"] += a.cout
            c["dernier"], c["app"] = a.instant, a.app_id
    bilan["sessions_par_application_jour"] = db.executer_en_nombre(journal.RESUMER_SESSION, [
        [c["app"], instant_de(s).date(), s, objets.get(str(s), {}).get("objet"), c["etapes"], c["tokens"], c["cout"], c["dernier"]]
        for s, c in cumuls.items()])
    journal_(f"  sessions         {len(cumuls)} sessions")

    # --- usage consolidé, jour par jour ---------------------------------------------------------
    jours = sorted({a.jour for a in appels})
    bilan["usage_par_equipe_mois"] = sum(consolider_jour(ctx, jour)["lignes"] for jour in jours)
    journal_(f"  usage            {len(jours)} jours consolidés, {bilan['usage_par_equipe_mois']} lignes")

    bilan["secondes"] = round(time.perf_counter() - debut, 1)
    return bilan
