"""Partie 2, E1 : connecteurs vers des fournisseurs réels, essayés contre un faux fournisseur local.

Aucun appel ne sort de la machine : les adresses sont celles du faux fournisseur (127.0.0.1).
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from aiguilleur.cassandra_db import journal
from aiguilleur.connecteurs import registre
from aiguilleur.connecteurs.faux_serveur import CLE_DE_DEMONSTRATION, FauxFournisseur
from aiguilleur.connecteurs.http import Connecteur, ReglageFournisseur
from aiguilleur.domaine import Demande
from aiguilleur.experiences.banc import application_d_essai
from aiguilleur.redis_db import controle
from aiguilleur.services.passerelle import Passerelle
from aiguilleur.simulation.fournisseurs import ErreurFournisseur

REGLAGES = """
[[fournisseur]]
id = "essai-openai"
protocole = "openai"
adresse = "{adresse}"
variable_cle = "AIGUILLEUR_CLE_ESSAI"
delai = 2

  [[fournisseur.modele]]
  id = "essai-chat"
  nom_api = "gpt-de-test"
  taches = ["dialogue"]
  secours = ["aquilon-moyen"]
  prix_entree = "9.00"
  prix_sortie = "30.00"

[[fournisseur]]
id = "essai-anthropic"
protocole = "anthropic"
adresse = "{adresse}"
variable_cle = "AIGUILLEUR_CLE_ESSAI"

  [[fournisseur.modele]]
  id = "essai-messages"
  taches = ["dialogue"]
  prix_entree = "9.00"
  prix_sortie = "30.00"
"""


def unique() -> str:
    return f"Question {uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
def faux():
    serveur = FauxFournisseur().demarrer()
    yield serveur
    serveur.arreter()


@pytest.fixture(scope="module")
def fichier(tmp_path_factory, faux) -> Path:
    chemin = tmp_path_factory.mktemp("reglages") / "connecteurs.toml"
    chemin.write_text(REGLAGES.format(adresse=faux.adresse), encoding="utf-8")
    return chemin


@pytest.fixture(scope="module")
def cle_essai(ctx, fichier) -> str:
    """Une application à part, autorisée pour les deux modèles « réels » et pour leur secours simulé."""
    cle = application_d_essai(ctx, "essai-connecteurs", "essai-connecteurs", modeles=("aquilon-moyen",))
    registre.inscrire(ctx, fichier, ("essai-connecteurs",))
    return cle


def connecteurs(fichier: Path, cle: str | None) -> dict[str, Connecteur]:
    return {reglage.fournisseur_id: Connecteur(reglage, cle) for reglage, _ in registre.lire(fichier)}


def test_lecture_des_reglages(fichier, faux):
    lus = registre.lire(fichier)
    assert [r.fournisseur_id for r, _ in lus] == ["essai-openai", "essai-anthropic"]
    reglage, modeles = lus[0]
    assert reglage.adresse == faux.adresse and reglage.modeles == {"essai-chat": "gpt-de-test"}
    assert modeles[0].tarif.prix_entree == 9 and modeles[0].secours == ["aquilon-moyen"]


def test_reglages_sans_tarif_refuses(tmp_path):
    chemin = tmp_path / "sans_tarif.toml"
    chemin.write_text(REGLAGES.format(adresse="http://x").replace('prix_entree = "9.00"', 'prix_entree = ""', 1))
    with pytest.raises(registre.ReglagesInvalides, match="tarif"):
        registre.lire(chemin)


def test_le_modele_d_exemple_se_lit_mais_n_a_pas_de_tarif():
    with pytest.raises(registre.ReglagesInvalides, match="tarif"):
        registre.lire("config/connecteurs.exemple.toml")
    assert len(registre.lire("config/connecteurs.demo.toml")) == 2
    inventaire = registre.lire("config/connecteurs.exemple.toml", tarifs_obligatoires=False)
    assert len(inventaire) == 7 and inventaire[0][1][0].tarif.prix_entree is None


def test_adresse_remplacee_par_variable(fichier, monkeypatch):
    monkeypatch.setenv("AIGUILLEUR_ADRESSE_ESSAI_OPENAI", "http://127.0.0.1:1/v1")
    assert registre.lire(fichier)[0][0].adresse == "http://127.0.0.1:1/v1"


def test_rien_d_actif_sans_variable(monkeypatch):
    monkeypatch.delenv(registre.VARIABLE, raising=False)
    assert registre.connecteurs() == {}


@pytest.mark.parametrize("modele", ["essai-chat", "essai-messages"])
def test_appel_reel_par_les_deux_protocoles(ctx, fichier, cle_essai, faux, modele):
    passerelle = Passerelle(ctx, registre.FournisseursMixtes(ctx, connecteurs(fichier, CLE_DE_DEMONSTRATION)))
    rep = passerelle.traiter(Demande(cle_essai, unique(), modele=modele, temperature=0.0, sortie_max=64))
    assert rep.verdict == "servi" and rep.modele_servi == modele
    assert rep.texte.startswith("Réponse du fournisseur local")
    assert any("(réel)" in op.operation for op in rep.trace)
    assert journal.lire_appel(ctx.db, rep.appel_id).statut == "ok"
    recu = faux.recus[-1]
    assert recu["model"] == ("gpt-de-test" if modele == "essai-chat" else "essai-messages")
    assert recu["max_tokens"] == 64


def test_cle_absente_puis_repli_sur_le_secours_simule(ctx, fichier, cle_essai):
    passerelle = Passerelle(ctx, registre.FournisseursMixtes(ctx, connecteurs(fichier, None)))
    rep = passerelle.traiter(Demande(cle_essai, unique(), modele="essai-chat", temperature=0.7))
    assert rep.verdict == "servi" and rep.modele_servi == "aquilon-moyen"
    assert rep.essais == ["essai-chat:echec", "aquilon-moyen"]
    assert any("clé absente : variable AIGUILLEUR_CLE_ESSAI non définie" in op.resultat for op in rep.trace)


def test_cle_refusee_par_le_fournisseur(ctx, fichier):
    reglage, modeles = registre.lire(fichier)[0]
    with pytest.raises(ErreurFournisseur, match="401"):
        Connecteur(reglage, "mauvaise-cle").appeler(modeles[0], "Bonjour", 16, 0.0)


def test_erreur_500_et_delai_depasse(ctx):
    from aiguilleur.redis_db import catalogue as catalogue_r
    m = catalogue_r.lire_modele(ctx.r, ctx.cles, "aquilon-moyen")
    en_panne = FauxFournisseur(statut=503).demarrer()
    lent = FauxFournisseur(latence_ms=1500).demarrer()
    try:
        r = ReglageFournisseur("x", "x", "openai", en_panne.adresse, "V")
        with pytest.raises(ErreurFournisseur, match="503"):
            Connecteur(r, CLE_DE_DEMONSTRATION).appeler(m, "Bonjour", 16, 0.0)
        r = ReglageFournisseur("x", "x", "openai", lent.adresse, "V", delai=0.3)
        with pytest.raises(ErreurFournisseur, match="délai dépassé"):
            Connecteur(r, CLE_DE_DEMONSTRATION).appeler(m, "Bonjour", 16, 0.0)
        r = ReglageFournisseur("x", "x", "openai", "http://127.0.0.1:1/v1", "V", delai=0.5)
        with pytest.raises(ErreurFournisseur, match="injoignable"):
            Connecteur(r, CLE_DE_DEMONSTRATION).appeler(m, "Bonjour", 16, 0.0)
    finally:
        en_panne.arreter()
        lent.arreter()


def test_la_cle_ne_figure_ni_dans_la_trace_ni_dans_l_erreur(ctx, fichier, cle_essai):
    secret = "cle-qui-ne-doit-jamais-apparaitre"
    passerelle = Passerelle(ctx, registre.FournisseursMixtes(ctx, connecteurs(fichier, secret)))
    rep = passerelle.traiter(Demande(cle_essai, unique(), modele="essai-chat", temperature=0.7))
    textes = [op.operation + " " + op.resultat for op in rep.trace] + rep.essais + [rep.motif]
    assert not any(secret in t for t in textes)
    assert any("échec : 401" in op.resultat for op in rep.trace)


def test_modeles_inscrits_dans_les_deux_bases(ctx, cle_essai):
    from aiguilleur.empreintes import empreinte_cle
    from aiguilleur.services import consultation
    for modele_id in ("essai-chat", "essai-messages"):
        m, origine = consultation.fiche_modele(ctx, modele_id)
        assert m is not None and m.fournisseur_id.startswith("essai-")
    profil, _ = consultation.profil_de_la_cle(ctx, empreinte_cle(cle_essai))
    assert controle.modele_autorise(ctx.r, ctx.cles, profil["app_id"], "essai-messages")
