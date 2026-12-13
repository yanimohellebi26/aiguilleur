"""L'interface de démonstration : chaque écran s'affiche sans erreur et ses boutons fonctionnent.

Les écrans tournent sans navigateur (streamlit.testing.AppTest), sur le keyspace et la base Redis
des tests : les variables d'environnement sont posées avant la première connexion de l'interface.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from aiguilleur.simulation.generateur import cle_de_demonstration

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest

INTERFACE = Path(__file__).resolve().parents[1] / "interface"


@pytest.fixture(autouse=True)
def bases_de_test(ctx, monkeypatch):
    monkeypatch.setenv("AIGUILLEUR_KEYSPACE", ctx.config.keyspace)
    monkeypatch.setenv("AIGUILLEUR_REDIS_BASE", str(ctx.config.redis_base))
    monkeypatch.setenv("AIGUILLEUR_REDIS_PREFIXE", ctx.config.prefixe)
    # le jeu des tests est généré avec la graine 7 : ses clés de démonstration en dépendent
    monkeypatch.syspath_prepend(str(INTERFACE))
    import ecrans
    monkeypatch.setattr(ecrans, "cle_de_demonstration", lambda app_id: cle_de_demonstration(app_id, graine=7))


def ecran(nom: str) -> AppTest:
    code = f"import sys\nsys.path.insert(0, {str(INTERFACE)!r})\nimport ecrans\necrans.{nom}()\n"
    return AppTest.from_string(code, default_timeout=60).run()


def sans_exception(at: AppTest) -> None:
    assert not at.exception, [e.value for e in at.exception]


def bouton(at: AppTest, libelle: str):
    return next(b for b in at.button if b.label == libelle)


@pytest.mark.parametrize("nom", ["accueil", "console", "trafic", "historique", "catalogue", "laboratoire",
                                 "traces_d_agents", "essais_de_charge"])
def test_chaque_ecran_s_affiche(nom):
    sans_exception(ecran(nom))


def test_console_envoie_un_appel_et_montre_sa_trace():
    at = ecran("console")
    at.text_area[0].set_value("Quel est le délai de livraison ? (test de l'interface)")
    bouton(at, "Envoyer").click().run()
    sans_exception(at)
    assert at.success, [m.value for m in at.error]
    assert len(at.table) >= 3                           # trace, Redis, Cassandra


def test_catalogue_trouve_des_modeles_de_code():
    at = ecran("catalogue")
    sans_exception(at)
    assert len(at.table[0].value) > 0


def test_laboratoire_arret_puis_reconciliation():
    at = ecran("laboratoire")
    at.radio[0].set_value("apres_intention")
    bouton(at, "Envoyer un appel et arrêter la passerelle").click().run()
    sans_exception(at)
    apres_arret = at.table[0].value
    assert list(apres_arret.iloc[0])[1] == "présent"          # marqueur Redis laissé par l'arrêt
    bouton(at, "Lancer la réconciliation").click().run()
    sans_exception(at)
    apres = at.table[0].value
    assert list(apres.iloc[0])[2] == "absent"                  # marqueur retiré
    assert "interrompu" in list(apres.iloc[2])[2]              # appel consigné « interrompu »


def test_laboratoire_budget_jamais_depasse():
    at = ecran("laboratoire")
    bouton(at, "Lancer les appels").click().run()
    sans_exception(at)
    controles = at.table[-1].value
    assert list(controles.iloc[0])[3] == "≤ plafond"
    assert list(controles.iloc[1])[3] == "= Redis"


def test_traces_d_agents_execute_l_agent_et_montre_l_arbre():
    at = ecran("traces_d_agents")
    bouton(at, "Exécuter l'agent de démonstration").click().run()
    sans_exception(at)
    assert at.metric[0].value != "0" and len(at.dataframe) >= 1      # bilan et arbre de la trace


def test_panneau_de_la_console_suit_la_voie_de_l_appel():
    at = ecran("console")
    at.text_area[0].set_value("Combien coûte l'abonnement annuel ? (test du panneau)")
    bouton(at, "Envoyer").click().run()
    premier = next(m.value for m in at.markdown if 'class="panneau"' in m.value)
    bouton(at, "Envoyer").click().run()                     # même requête à température 0 : le cache
    second = next(m.value for m in at.markdown if 'class="panneau"' in m.value)
    assert "8. fournisseur" in premier and "bifurcation" in premier
    assert premier.count('class="voie"') == 9                 # dix stations, neuf tronçons allumés
    assert "réponse trouvée" in second and second.count('class="voie"') == 6   # 1→5, bifurcation, 9→10


def test_essais_de_charge_montre_les_mesures():
    at = ecran("essais_de_charge")
    sans_exception(at)
    if (INTERFACE.parent / "resultats" / "charge_mesures.csv").exists():
        assert len(at.table) == 1 and len(at.table[0].value) > 0
