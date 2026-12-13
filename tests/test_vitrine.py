"""Le site de relecture : le panneau de la passerelle, le contrôle de ce qui part en ligne, la construction."""

import json

import pytest

from aiguilleur.vitrine import construction, enregistrement, panneau


@pytest.mark.parametrize("base, operation, etape", [
    ("Redis", "HGETALL aiguilleur:cle:01307bc2…", 1),
    ("Redis", "INCR aiguilleur:quota:01307bc2…:29953028 ; EXPIRE 120", 2),
    ("Redis", "ZINTERSTORE (tâche dialogue ∩ actifs ∩ autorisés, poids sur le prix) ; ZRANGE 0 0", 4),
    ("Redis", "GET aiguilleur:cache:gen:aquilon-petit ; GET …:cache:rep:<empreinte de la requête>", 5),
    ("Redis", "WATCH aiguilleur:budget:support:2026-12 ; HMGET plafond engage ; MULTI ; EXEC", 6),
    ("Cassandra", "INSERT INTO appels_par_id (…, statut) VALUES (…, 'en_cours') USING TTL 86400", 7),
    ("Fournisseur", "appel de aquilon-petit chez aquilon (simulé)", 8),
    ("Cassandra", "INSERT INTO appels_par_application_jour, appels_par_modele_jour, appels_par_id", 9),
    ("Redis", "MULTI ; HINCRBY budget engage (coût réel − réservé) ; ZREM …:appels:en_cours ; EXEC", 10),
])
def test_chaque_operation_tombe_sur_son_etape(base, operation, etape):
    assert panneau.etape_de(base, operation) == etape


def test_le_controle_de_publication_refuse_cles_et_adresses():
    enregistrement.verifier_publiable('{"texte": "rien à signaler"}')
    for fuite in ["oct_assistant-support_0123456789abcdef", "ecrire à quelqu.un@exemple.fr", "password = hunter2hunter2"]:
        with pytest.raises(ValueError):
            enregistrement.verifier_publiable(fuite)


@pytest.mark.skipif(not enregistrement.FICHIER.exists(), reason="pas d'enregistrement : ./aiguilleur vitrine enregistrer")
def test_le_site_se_construit_sans_rien_de_prive(tmp_path):
    sortie = construction.construire(tmp_path / "dist")
    noms = {p.relative_to(sortie).as_posix() for p in sortie.rglob("*") if p.is_file()}
    assert {"index.html", "app.js", "style.css", "donnees.js", "aiguille.svg", "vercel.json"} <= noms
    assert not any("PLAN" in n.upper() for n in noms)
    donnees = json.loads((sortie / "donnees.js").read_text(encoding="utf-8").removeprefix("window.AIGUILLEUR = ").rstrip(";\n"))
    assert {"console", "trafic", "historique", "catalogue", "laboratoire", "traces", "bases", "schema"} <= set(donnees)
    assert {c["verdict"] for c in donnees["console"]} >= {"servi", "cache", "refuse"}
    assert len(donnees["trafic"]["releves"]) >= 5
    assert "{{" not in (sortie / "index.html").read_text(encoding="utf-8")


def test_l_attente_du_fournisseur_se_compte_fil_par_fil():
    """Deux appels simultanés : chacun ne retranche que sa propre attente du temps de la passerelle."""
    import threading
    from aiguilleur.simulation.fournisseurs import FournisseursSimules
    f = FournisseursSimules(ctx=None)
    vus = {}

    def fil(nom, attente):
        f.attente_cumulee += attente
        vus[nom] = f.attente_cumulee

    fils = [threading.Thread(target=fil, args=(n, a)) for n, a in (("a", 0.5), ("b", 2.0))]
    for t in fils:
        t.start()
    for t in fils:
        t.join()
    assert vus == {"a": 0.5, "b": 2.0} and f.attente_cumulee == 0.0


def test_le_bundle_astra_en_base64_devient_un_fichier_prive():
    """Hébergé sans fichiers, le Secure Connect Bundle arrive encodé dans l'environnement."""
    import base64
    import os
    import stat
    from aiguilleur.config import Config
    from aiguilleur.connexions import chemin_du_bundle
    contenu = b"PK\x03\x04 bundle de test"
    chemin = chemin_du_bundle(Config(astra_bundle_base64=base64.b64encode(contenu).decode()))
    try:
        assert open(chemin, "rb").read() == contenu
        assert stat.S_IMODE(os.stat(chemin).st_mode) == 0o600
    finally:
        os.remove(chemin)
        os.rmdir(os.path.dirname(chemin))
    assert chemin_du_bundle(Config(astra_bundle="/chemin/du/bundle.zip")) == "/chemin/du/bundle.zip"
    assert chemin_du_bundle(Config()) == ""
