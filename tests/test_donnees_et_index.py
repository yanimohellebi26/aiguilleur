"""Jeu de données, index Redis, opérations rejouables, accord entre les deux bases."""

from __future__ import annotations

import json
import random
import uuid
from decimal import Decimal

from aiguilleur.cassandra_db import catalogue as catalogue_c
from aiguilleur.cassandra_db import comptes, journal, schema
from aiguilleur.domaine import OK, Appel, maintenant, mois_de, nouvel_identifiant
from aiguilleur.redis_db import catalogue as catalogue_r
from aiguilleur.redis_db import controle
from aiguilleur.services import administration, consolidation, synchronisation
from aiguilleur.simulation.generateur import Generateur


def test_generation_reproductible(tmp_path):
    a = Generateur("petit", graine=11).generer().ecrire(tmp_path / "a")
    b = Generateur("petit", graine=11).generer().ecrire(tmp_path / "b")
    c = Generateur("petit", graine=12).generer().ecrire(tmp_path / "c")
    assert a["empreintes"] == b["empreintes"]
    assert a["empreintes"]["appels.csv"] != c["empreintes"]["appels.csv"]
    assert json.loads((tmp_path / "a" / "MANIFESTE.json").read_text())["volumes"]["appels"] > 1000


def test_schema_attendu(ctx):
    tables = {t["table"]: t for t in schema.decrire(ctx.db, ctx.config)}
    assert len(tables) == 15                       # 13 de la partie 1, 2 pour les traces d'agents (06_traces.cql)
    assert tables["appels_par_application_jour"]["partition"] == "app_id, jour"
    assert tables["appels_par_application_jour"]["clustering"] == "appel_id DESC"
    assert tables["usage_par_equipe_mois"]["clustering"] == "jour DESC, app_id ASC, modele_id ASC"


def test_recherche_par_index_identique_au_parcours_des_fiches(ctx):
    """La recherche par intersection d'index rend exactement ce que rendrait la lecture de toutes les fiches."""
    modeles = catalogue_c.tous_les_modeles(ctx.db)
    tirage = random.Random(3)
    for _ in range(40):
        taches = tuple(tirage.sample(["dialogue", "code", "resume", "extraction", "raisonnement", "vision"], tirage.randint(1, 2)))
        c = catalogue_r.Criteres(taches=taches, prix_max=tirage.choice([None, 0.5, 2.0, 6.0]),
                                 contexte_min=tirage.choice([None, 64_000, 128_000]),
                                 qualite_min=tirage.choice([None, 70, 90]), tri=tirage.choice(["prix", "qualite", "contexte"]),
                                 limite=50)
        attendu = {m.modele_id for m in modeles
                   if m.statut == "actif" and set(taches) <= m.taches
                   and (c.prix_max is None or float(m.prix_mixte) <= c.prix_max)
                   and (c.contexte_min is None or m.fenetre_contexte >= c.contexte_min)
                   and (c.qualite_min is None or m.qualite >= c.qualite_min)}
        resultat = catalogue_r.rechercher(ctx.r, ctx.cles, c)
        assert {i for i, _ in resultat} == attendu
        scores = [s for _, s in resultat]
        assert scores == sorted(scores, reverse=(c.tri != "prix"))
    assert ctx.r.keys(f"{ctx.cles.p}:tmp:*") == []          # (KEYS : contrôle de test, pas un besoin métier)


def test_index_coherents_apres_modifications(ctx):
    """Après une série de modifications du catalogue, Redis reste d'accord avec Cassandra."""
    origine = catalogue_c.lire_modele(ctx.db, "boree-rapide")
    try:
        administration.changer_tarif(ctx, "boree-rapide", Decimal("0.90"), Decimal("3.10"))
        administration.changer_statut(ctx, "boree-rapide", "inactif")
        administration.changer_taches(ctx, "boree-rapide", ajouter={"code"}, retirer={"traduction"})
        assert "boree-rapide" not in dict(catalogue_r.moins_chers_pour(ctx.r, ctx.cles, "resume", 50))
        assert "boree-rapide" in ctx.r.smembers(ctx.cles.idx_tache("code"))
        assert "boree-rapide" not in ctx.r.smembers(ctx.cles.idx_tache("traduction"))
        assert synchronisation.verifier_catalogue(ctx) == []
    finally:
        administration.changer_taches(ctx, "boree-rapide", ajouter={"traduction"}, retirer={"code"})
        administration.changer_statut(ctx, "boree-rapide", origine.statut)
        administration.changer_tarif(ctx, "boree-rapide", origine.tarif.prix_entree, origine.tarif.prix_sortie)
    assert synchronisation.verifier_catalogue(ctx) == []


def test_ecart_detecte_puis_repare(ctx):
    catalogue_r.modifier_fiche_seule(ctx.r, ctx.cles, "ceres-nano", {"statut": "inactif"})     # fiche modifiée sans ses index
    ctx.r.srem(ctx.cles.idx_tache("dialogue"), "eole-8")
    ecarts = synchronisation.verifier_catalogue(ctx)
    assert any("ceres-nano" in e for e in ecarts) and any("eole-8" in e for e in ecarts)
    synchronisation.reconcilier(ctx)
    assert synchronisation.verifier_catalogue(ctx) == []


def test_consignation_rejouable(ctx):
    """Réécrire le même appel ne crée pas de doublon : toutes les écritures portent une clé primaire complète."""
    # Coût nul : cette ligne est écrite sans passer par la passerelle, elle ne doit pas peser sur le budget.
    a = Appel(nouvel_identifiant(), "tri-tickets", "support", OK, "extraction", "ceres-nano", "ceres-nano", "ceres",
              120, 30, Decimal(0), Decimal(0), 400, prompt="p", reponse="r")
    avant = journal.compter_appels(ctx.db, "tri-tickets", a.jour)
    for _ in range(3):
        journal.clore_appel(ctx.db, a, 60)
    assert journal.compter_appels(ctx.db, "tri-tickets", a.jour) == avant + 1


def test_consolidation_rejouable_et_exacte(ctx):
    jour = maintenant().date()
    premier = consolidation.consolider_jour(ctx, jour)
    second = consolidation.consolider_jour(ctx, jour)
    assert (premier["lignes"], premier["appels"], premier["cout"]) == (second["lignes"], second["appels"], second["cout"])
    for equipe in ("support", "recherche"):
        usage = sum(l.cout for l in journal.usage_de_l_equipe(ctx.db, equipe, mois_de(jour), jour=jour))
        applications = [a.app_id for a in comptes.applications_de_l_equipe(ctx.db, equipe)]
        journal_ = sum(l.cout or 0 for app in applications for l in journal.journee_de_l_application(ctx.db, app, jour))
        assert usage == journal_


def test_budgets_d_accord(ctx):
    """En fin de session de tests, aucune réservation ne traîne et les budgets des deux bases concordent."""
    synchronisation.reprendre_les_appels_interrompus(ctx)
    assert controle.appels_en_cours(ctx.r, ctx.cles) == []
    assert all(b["d_accord"] for b in synchronisation.verifier_budgets(ctx) if b["engage_redis"] is not None)


def test_liberation_d_une_reservation(ctx):
    mois = mois_de(maintenant())
    controle.initialiser_budget(ctx.r, ctx.cles, "essai-liberation", mois, 1000, 0)
    appel_id = uuid.uuid1()
    r1 = controle.reserver(ctx.r, ctx.cles, "essai-liberation", mois, 600, appel_id)
    r2 = controle.reserver(ctx.r, ctx.cles, "essai-liberation", mois, 600, uuid.uuid1())
    assert r1.acceptee and not r2.acceptee and r2.engage == 600
    controle.liberer(ctx.r, ctx.cles, "essai-liberation", mois, 600, appel_id)
    assert controle.lire_budget(ctx.r, ctx.cles, "essai-liberation", mois)["engage"] == 0
    ctx.r.delete(ctx.cles.budget("essai-liberation", mois))
