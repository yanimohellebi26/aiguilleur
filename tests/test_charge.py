"""Partie 2, E4 : le client des essais de charge et le résumé des mesures."""

from __future__ import annotations

import math
import random
import time
from urllib.parse import urlparse

from aiguilleur.experiences import charge, charge_client
from aiguilleur.experiences.banc import application_d_essai


def test_les_trois_charges():
    tirage, poids = random.Random(1), charge_client._poids_zipf(charge_client.N_QUESTIONS)
    miss = [charge_client.requete("miss", tirage, "s", 0, i, poids) for i in range(50)]
    assert len({r["messages"][0]["content"] for r in miss}) == 50 and {r["temperature"] for r in miss} == {0.7}
    hit = [charge_client.requete("hit", tirage, "s", 0, i, poids) for i in range(50)]
    assert len({r["messages"][0]["content"] for r in hit}) == 1 and {r["temperature"] for r in hit} == {0.0}
    mixte = [charge_client.requete("mixte", tirage, "s", 0, i, poids) for i in range(2000)]
    part = sum(r["temperature"] == 0.0 for r in mixte) / len(mixte)
    assert 0.65 < part < 0.75
    assert len({r["messages"][0]["content"] for r in mixte}) < 500          # des questions reviennent


def test_un_client_contre_l_api(ctx, api):
    cle = application_d_essai(ctx, "essai-charge", "essai-charge", modeles=("aquilon-moyen",))
    port = urlparse(api).port
    depart = time.time() + 0.2
    mesures = charge_client.client(port, cle, "mixte", "test", 0, depart, depart + 1.2, 0.2, graine=5)
    assert len(mesures) > 20
    assert all(statut == 200 and verdict in ("servi", "cache") for _, _, verdict, statut in mesures)
    assert all(not math.isnan(p) and 0 < p < duree for duree, p, _, _ in mesures)   # la passerelle est dans l'aller-retour
    assert any(v == "cache" for _, _, v, _ in mesures)


def _lignes():
    return [{"charge": c, "travailleurs": 1, "clients": n, "duree_s": 8, "requetes": 100 * n, "servis": 100 * n,
             "debit_par_s": 12.5 * n, "client_p50_ms": 3.0, "client_p95_ms": 5.0, "client_p99_ms": 7.0,
             "passerelle_p50_ms": 2.0, "passerelle_p95_ms": 4.0, "passerelle_p99_ms": 6.0,
             "part_cache": 0.5 if c == "mixte" else 0.0, "refus": 0, "erreurs": 0}
            for c in ("miss", "hit", "mixte") for n in (1, 2)]


def test_resume_des_mesures():
    lignes = _lignes()
    infos = {"date": "2026-12-13 10:00 UTC", "processeur": "x", "coeurs_logiques": 16, "systeme": "Linux",
             "python": "3.13", "uvicorn": "0", "starlette": "0", "redis_py": "0"}
    texte = charge.resume_markdown(lignes, infos, "rapide")
    assert "4,00 ms au 95e" in texte and "50,0 %" in texte and "sans refus ni erreur" in texte


def test_figures_refaites_depuis_le_csv(tmp_path, monkeypatch):
    from aiguilleur.experiences import mesures
    monkeypatch.setattr(mesures, "RESULTATS", tmp_path)
    monkeypatch.setattr(charge, "RESULTATS", tmp_path)
    mesures.ecrire_csv("charge_mesures", _lignes())
    assert charge.lire_mesures() == _lignes()                       # mêmes valeurs, mêmes types
