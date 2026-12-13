"""Les règles métier R1 à R9, vérifiées sur les deux bases."""

from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from conftest import FournisseursEspions, raccourcir
from aiguilleur import argent
from aiguilleur.cassandra_db import catalogue as catalogue_c
from aiguilleur.cassandra_db import journal
from aiguilleur.domaine import Demande, instant_de, maintenant, mois_de
from aiguilleur.empreintes import compter_tokens
from aiguilleur.redis_db import controle, sessions
from aiguilleur.redis_db import fournisseurs as sante
from aiguilleur.scenarios import preparer_le_laboratoire
from aiguilleur.services import ArretSimule, administration, consultation, synchronisation
from aiguilleur.services.passerelle import POINTS_D_ARRET, Passerelle


def unique(texte: str = "Question") -> str:
    return f"{texte} {uuid.uuid4().hex[:8]}"


def consignes(ctx, app_id: str) -> int:
    return journal.compter_appels(ctx.db, app_id, maintenant().date())


# --- R1 : un appel refusé n'atteint aucun fournisseur --------------------------------------------

def test_r1_cle_inconnue(ctx, passerelle, espions):
    rep = passerelle.traiter(Demande("oct_cle_qui_n_existe_pas", unique()))
    assert (rep.verdict, rep.motif) == ("refuse", "cle_inconnue")
    assert espions.sollicites == [] and rep.appel_id is None


def test_r1_modele_non_autorise(ctx, passerelle, espions, cle):
    rep = passerelle.traiter(Demande(cle(), unique(), modele="boree-penseur"))
    assert (rep.verdict, rep.motif) == ("refuse", "modele_non_autorise")
    assert espions.sollicites == []


def test_r1_quota_depasse(ctx, passerelle, espions, cle):
    """prototype-vocal : 30 appels par fenêtre. Le 31e et les suivants sont refusés et ne sont pas consignés."""
    c = cle("prototype-vocal")
    if 60 - time.time() % 60 < 3:                      # ne pas chevaucher deux fenêtres
        time.sleep(3.1)
    avant = consignes(ctx, "prototype-vocal")
    reponses = [passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7, sortie_max=20))
                for _ in range(35)]
    assert [r.verdict for r in reponses].count("servi") == 30
    assert all(r.motif == "quota_depasse" for r in reponses[30:])
    assert len(espions.sollicites) == 30
    assert consignes(ctx, "prototype-vocal") - avant == 30


def test_r1_budget_epuise(ctx, passerelle, espions):
    c = preparer_le_laboratoire(ctx)
    aujourd_hui = maintenant().date()
    depense = consultation.depense_du_mois(ctx, "labo", mois_de(aujourd_hui), aujourd_hui)
    administration.changer_budget(ctx, "labo", argent.en_euros(depense + 10))          # 10 micro-euros de reliquat
    consultation.reconstruire_budget(ctx, "labo", mois_de(aujourd_hui), aujourd_hui)
    rep = passerelle.traiter(Demande(c, unique(), modele="dedale-pro", tache="raisonnement", temperature=0.7))
    assert (rep.verdict, rep.motif) == ("refuse", "budget_epuise")
    assert espions.sollicites == []


# --- R2 : le budget n'est jamais dépassé, même sous concurrence ----------------------------------

def test_r2_budget_respecte_sous_concurrence(ctx):
    c = preparer_le_laboratoire(ctx)
    passerelle = Passerelle(ctx)
    m = catalogue_c.lire_modele(ctx.db, "dedale-pro")
    prompts = [unique("Analyse la clause") for _ in range(24)]
    estimation = max(argent.en_micros(m.cout(compter_tokens(p) + 2000, 400)) for p in prompts)
    aujourd_hui = maintenant().date()
    mois = mois_de(aujourd_hui)
    depense = consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui)
    plafond = depense + int(5.5 * estimation)                                          # de quoi réserver 5 appels
    administration.changer_budget(ctx, "labo", argent.en_euros(plafond))
    consultation.reconstruire_budget(ctx, "labo", mois, aujourd_hui)
    barriere = threading.Barrier(len(prompts))
    plus_haut = []

    def appeler(p):
        barriere.wait()
        rep = passerelle.traiter(Demande(c, p, modele="dedale-pro", tache="raisonnement", temperature=0.7,
                                         sortie_max=400, tokens_contexte=2000))
        plus_haut.append(controle.lire_budget(ctx.r, ctx.cles, "labo", mois)["engage"])
        return rep

    with ThreadPoolExecutor(max_workers=len(prompts)) as groupe:
        reponses = list(groupe.map(appeler, prompts))
    servis = [r for r in reponses if r.verdict == "servi"]
    budget = controle.lire_budget(ctx.r, ctx.cles, "labo", mois)
    assert 5 <= len(servis) <= len(prompts)                 # au moins les 5 premiers ; d'autres après les premiers soldes
    assert max(plus_haut) <= plafond and budget["engage"] <= plafond
    assert budget["engage"] == consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui)
    assert all(r.motif == "budget_epuise" for r in reponses if r.verdict == "refuse")


# --- R3 : une réponse n'est réutilisée que pour une requête identique, et pendant sa validité -----

def test_r3_cache_requete_identique(ctx, passerelle, espions, cle):
    c = cle("sql-copilote")
    d = Demande(c, unique("Écris une requête SQL"), modele="boree-code", tache="code", sortie_max=200)
    assert passerelle.traiter(d).verdict == "servi"
    deuxieme = passerelle.traiter(d)
    assert deuxieme.verdict == "cache" and deuxieme.cout == 0
    assert len(espions.sollicites) == 1
    assert journal.lire_appel(ctx.db, deuxieme.appel_id).statut == "cache"          # consigné quand même
    for variante in (Demande(c, d.prompt, modele="boree-code", tache="code", sortie_max=300),
                     Demande(c, d.prompt, modele="boree-code", tache="code", sortie_max=200, temperature=0.7),
                     Demande(c, d.prompt, modele="fortuna-code", tache="code", sortie_max=200),
                     Demande(c, d.prompt + " ", modele="boree-code", tache="code", sortie_max=200)):
        assert passerelle.traiter(variante).verdict == "servi"


def test_r3_cache_expire_et_invalidation(ctx, espions, cle):
    court = raccourcir(ctx, ttl_cache=1)
    passerelle = Passerelle(court, espions)
    c = cle("sql-copilote")
    d = Demande(c, unique("Optimise la requête"), modele="eole-code", tache="code", sortie_max=100)
    assert passerelle.traiter(d).verdict == "servi"
    assert passerelle.traiter(d).verdict == "cache"
    time.sleep(1.3)
    assert passerelle.traiter(d).verdict == "servi"            # la réponse a expiré
    assert passerelle.traiter(d).verdict == "cache"
    version = catalogue_c.lire_modele(ctx.db, "eole-code").version
    administration.publier_version(ctx, "eole-code", "essai")
    assert passerelle.traiter(d).verdict == "servi"            # nouvelle version : réponses caduques
    administration.publier_version(ctx, "eole-code", version)


# --- R4 : pas de dépense sans trace ---------------------------------------------------------------

def test_r4_appel_servi_consigne_partout(ctx, passerelle, cle):
    rep = passerelle.traiter(Demande(cle(), unique(), modele="aquilon-moyen", temperature=0.7))
    jour = instant_de(rep.appel_id).date()
    ligne = journal.lire_appel(ctx.db, rep.appel_id)
    assert ligne.statut == "ok" and ligne.cout == rep.cout and ligne.prompt
    assert journal.lire_appel_de_l_application(ctx.db, "assistant-support", jour, rep.appel_id).cout == rep.cout
    assert any(l.appel_id == rep.appel_id for l in journal.appels_du_modele(ctx.db, "aquilon-moyen", jour, "ok", 1000))
    assert not any(str(rep.appel_id) in m for m, _ in controle.appels_en_cours(ctx.r, ctx.cles))


@pytest.mark.parametrize("point", list(POINTS_D_ARRET))
def test_r4_arret_brutal_puis_reconciliation(ctx, passerelle, cle, point):
    """Quel que soit le point d'arrêt : après réconciliation, Redis et Cassandra comptent la même dépense."""
    aujourd_hui = maintenant().date()
    mois = mois_de(aujourd_hui)
    with pytest.raises(ArretSimule) as arret:
        passerelle.traiter(Demande(cle(), unique(), modele="aquilon-moyen", temperature=0.7), arret=point)
    appel_id = arret.value.reponse.appel_id
    assert any(str(appel_id) in m for m, _ in controle.appels_en_cours(ctx.r, ctx.cles))     # réservation en suspens
    actions = synchronisation.reprendre_les_appels_interrompus(ctx)
    assert len(actions) == 1
    assert controle.appels_en_cours(ctx.r, ctx.cles) == []
    engage = controle.lire_budget(ctx.r, ctx.cles, "support", mois)["engage"]
    assert engage == consultation.depense_du_mois(ctx, "support", mois, aujourd_hui)
    ligne = journal.lire_appel(ctx.db, appel_id)
    attendu = {"apres_reservation": None, "apres_intention": "interrompu", "apres_fournisseur": "interrompu",
               "pendant_journal": "ok", "apres_journal": "ok"}[point]
    assert (ligne.statut if ligne else None) == attendu
    assert synchronisation.reprendre_les_appels_interrompus(ctx) == []                        # rejouable sans effet


# --- R5 : une clé révoquée est refusée dès la révocation -------------------------------------------

def test_r5_revocation(ctx, passerelle, espions, cle):
    c = cle()
    assert passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7)).verdict == "servi"
    administration.revoquer_cle(ctx, c)
    rep = passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7))
    assert (rep.verdict, rep.motif) == ("refuse", "cle_revoquee")
    assert len(espions.sollicites) == 1


def test_r5_revocation_interrompue_bornee_par_la_duree_de_vie(ctx, espions, cle):
    court = raccourcir(ctx, ttl_profil=1)
    passerelle = Passerelle(court, espions)
    c = cle()
    assert passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7)).verdict == "servi"
    with pytest.raises(ArretSimule):
        administration.revoquer_cle(ctx, c, arret_entre_les_bases=True)
    assert passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7)).verdict == "servi"   # écart
    time.sleep(1.3)
    assert passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7)).motif == "cle_revoquee"


# --- R6 : un changement de tarif ne modifie pas le coût des appels passés --------------------------

def test_r6_changement_de_tarif(ctx, passerelle, cle):
    c = cle("veille-scientifique")
    origine = catalogue_c.lire_modele(ctx.db, "eole-70").tarif
    d = dict(modele="eole-70", tache="resume", temperature=0.7, sortie_max=64, tokens_contexte=5000)
    avant = passerelle.traiter(Demande(c, unique(), **d))
    administration.changer_tarif(ctx, "eole-70", origine.prix_entree * 2, origine.prix_sortie * 2)
    try:
        apres = passerelle.traiter(Demande(c, unique(), **d))
        assert journal.lire_appel(ctx.db, avant.appel_id).cout == avant.cout
        par_token_avant = avant.cout / (avant.tokens_entree + avant.tokens_sortie)
        par_token_apres = apres.cout / (apres.tokens_entree + apres.tokens_sortie)
        assert par_token_apres > par_token_avant * Decimal("1.5")
        assert synchronisation.verifier_catalogue(ctx) == []
    finally:
        administration.changer_tarif(ctx, "eole-70", origine.prix_entree, origine.prix_sortie)


# --- R7 : le texte des prompts disparaît, les métadonnées restent ----------------------------------

def test_r7_duree_de_vie_du_texte(ctx, espions, cle):
    court = raccourcir(ctx, ttl_prompt=2)
    rep = Passerelle(court, espions).traiter(Demande(cle(), unique("Texte confidentiel"), modele="aquilon-petit", temperature=0.7))
    ligne = journal.lire_appel(ctx.db, rep.appel_id)
    assert ligne.prompt.startswith("Texte confidentiel") and ligne.reponse
    assert 0 < journal.duree_restante_du_texte(ctx.db, rep.appel_id) <= 2
    time.sleep(3.2)
    ligne = journal.lire_appel(ctx.db, rep.appel_id)
    assert ligne.prompt is None and ligne.reponse is None
    assert ligne.statut == "ok" and ligne.cout == rep.cout and ligne.tokens_sortie == rep.tokens_sortie


# --- R8 : une session sans activité est close -------------------------------------------------------

def test_r8_session_expire(ctx, espions, cle):
    court = raccourcir(ctx, ttl_session=1)
    passerelle = Passerelle(court, espions)
    c = cle("hemicycle")
    session_id = passerelle.ouvrir_session(c, "session de test")
    d = dict(modele="ceres-pro", tache="raisonnement", temperature=0.7, sortie_max=20, session_id=session_id)
    assert passerelle.traiter(Demande(c, unique(), **d)).verdict == "servi"
    assert passerelle.traiter(Demande(c, unique(), **d)).verdict == "servi"
    assert sessions.lire(ctx.r, ctx.cles, session_id)["etapes"] == "2"
    time.sleep(1.4)
    rep = passerelle.traiter(Demande(c, unique(), **d))
    assert (rep.verdict, rep.motif) == ("refuse", "session_close")
    assert [e.etape for e in journal.etapes_de_la_session(ctx.db, session_id)] == [1, 2]      # Cassandra garde les étapes
    assert str(session_id) not in [s for s, _ in sessions.actives(court.r, court.cles, 1)]


def test_r8_session_d_une_autre_application_refusee(ctx, passerelle, cle):
    session_id = passerelle.ouvrir_session(cle("hemicycle"), "session de test")
    rep = passerelle.traiter(Demande(cle("assistant-support"), unique(), modele="aquilon-petit", session_id=session_id))
    assert rep.motif == "session_close"


# --- R9 : un fournisseur suspendu n'est plus sollicité ----------------------------------------------

def test_r9_suspension_du_fournisseur(ctx, cle):
    court = raccourcir(ctx, duree_suspension=2)
    espions = FournisseursEspions(court)
    passerelle = Passerelle(court, espions)
    c = cle()
    d = dict(modele="aquilon-moyen", temperature=0.7, sortie_max=20)
    sante.lever_suspension(ctx.r, ctx.cles, "aquilon")
    sante.declarer_panne(ctx.r, ctx.cles, "aquilon", 30)
    try:
        for _ in range(3):                                   # trois échecs : seuil de suspension
            rep = passerelle.traiter(Demande(c, unique(), **d))
            assert rep.modele_servi == "ceres-flash" and rep.essais[0] == "aquilon-moyen:echec"
        assert sante.reste_de_suspension(ctx.r, ctx.cles, "aquilon") > 0
        espions.sollicites.clear()
        rep = passerelle.traiter(Demande(c, unique(), **d))
        assert rep.essais == ["aquilon-moyen:suspendu", "ceres-flash"]
        assert espions.sollicites == ["ceres"]               # aquilon n'a pas été sollicité
        sante.reparer(ctx.r, ctx.cles, "aquilon")
        time.sleep(2.3)                                      # la suspension se lève seule
        rep = passerelle.traiter(Demande(c, unique(), **d))
        assert rep.modele_servi == "aquilon-moyen"
    finally:
        sante.reparer(ctx.r, ctx.cles, "aquilon")
        sante.lever_suspension(ctx.r, ctx.cles, "aquilon")
