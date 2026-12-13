"""Partie 2, E3 : traces d'agents (arbre des étapes, appels de modèle et d'outils)."""

from __future__ import annotations

import uuid
import pytest
import requests

from aiguilleur.cassandra_db import traces as traces_c
from aiguilleur.domaine import Demande, maintenant
from aiguilleur.redis_db import traces as traces_r
from aiguilleur.services import traces
from aiguilleur.services.passerelle import Passerelle
from aiguilleur.simulation import agent
from aiguilleur.simulation.fournisseurs import FournisseursSimules


def test_imbrication_et_arbre(ctx, cle):
    c = cle("agent-onboarding")
    passerelle = Passerelle(ctx)
    session_id = passerelle.ouvrir_session(c, "essai d'arbre")
    t = traces.Traceur(ctx, session_id, "agent-onboarding")
    with t.span("agent", "racine", acteur="orchestrateur") as racine:
        with t.etape("première étape") as etape:
            with t.outil("recherche", entree="mot") as s:
                ouverts = traces_r.ouverts(ctx.r, ctx.cles, session_id)
                assert ouverts.keys() == {str(racine.span_id), str(etape.span_id), str(s.span_id)}
                s.sortie = "trois documents"
            rep = t.appeler(passerelle, Demande(c, f"Résume {uuid.uuid4().hex}", modele="ceres-flash", temperature=0.7))
        with pytest.raises(RuntimeError):
            with t.etape("étape qui échoue"):
                raise RuntimeError("panne de l'outil")
    assert rep.verdict == "servi"
    assert traces_r.ouverts(ctx.r, ctx.cles, session_id) == {}                 # tout est refermé
    spans = traces.lire_spans(ctx, session_id)
    assert [s.type for s in spans] == ["agent", "etape", "outil", "llm", "etape"]
    racines = traces.arbre(spans)
    assert len(racines) == 1 and [e.span.nom for e in racines[0].enfants] == ["première étape", "étape qui échoue"]
    etape = racines[0].enfants[0]
    assert [e.span.type for e in etape.enfants] == ["outil", "llm"]
    llm = etape.enfants[1].span
    assert llm.appel_id == rep.appel_id and llm.modele == "ceres-flash" and llm.acteur == "orchestrateur"
    assert llm.tokens == rep.tokens_entree + rep.tokens_sortie and llm.cout == rep.cout
    echec = racines[0].enfants[1].span
    assert echec.statut == "erreur" and echec.erreur == "panne de l'outil"
    assert [traces.branche(n) for n in traces.a_plat(racines)] == ["", "├─ ", "│  ├─ ", "│  └─ ", "└─ "]


def test_outil_compte_dans_redis_et_copie_dans_cassandra(ctx, cle):
    c = cle("agent-onboarding")
    session_id = Passerelle(ctx).ouvrir_session(c)
    t = traces.Traceur(ctx, session_id, "agent-onboarding")
    outil = f"outil_{uuid.uuid4().hex[:6]}"
    with t.span("agent", "racine"):
        with t.outil(outil):
            pass
        with pytest.raises(ValueError):
            with t.outil(outil):
                raise ValueError("délai dépassé")
    jour = maintenant().date()
    ligne = next(l for l in traces_r.outils_du_jour(ctx.r, ctx.cles, jour.isoformat()) if l["outil"] == outil)
    assert (ligne["appels"], ligne["erreurs"]) == (2, 1)
    lignes = traces_c.appels_de_l_outil(ctx.db, outil, jour)
    assert [l.statut for l in lignes] == ["erreur", "ok"]                     # du plus récent au plus ancien
    assert lignes[0].session_id == session_id and lignes[0].app_id == "agent-onboarding"


def test_appel_hors_trace_n_ecrit_pas_de_span(ctx, cle):
    c = cle("agent-onboarding")
    passerelle = Passerelle(ctx)
    session_id = passerelle.ouvrir_session(c)
    passerelle.traiter(Demande(c, "Bonjour", modele="ceres-flash", temperature=0.7, session_id=session_id))
    assert traces.lire_spans(ctx, session_id) == []                          # comportement de la partie 1


def test_agent_de_demonstration(ctx, cle):
    c = cle("agent-onboarding")
    session_id = agent.executer(ctx, Passerelle(ctx, FournisseursSimules(ctx)), c, graine=3)
    spans = traces.lire_spans(ctx, session_id)
    b = traces.bilan(spans)
    assert spans[0].type == "agent" and spans[0].parent_id is None
    assert b["llm"] >= 4 and b["outils"] >= 3
    noms = {s.nom for s in spans if s.type == "etape"}
    assert {"comprendre la demande", "chercher dans la documentation", "rédiger la réponse"} <= noms
    racines = traces.arbre(spans)
    assert len(racines) == 1 and len(traces.a_plat(racines)) == len(spans)   # aucun span orphelin
    assert sum(1 for s in spans if s.type == "llm" and s.appel_id is not None) == b["llm"]


def test_spans_envoyes_par_l_api(ctx, api, cle):
    c = cle("agent-onboarding")
    entetes = {"Authorization": f"Bearer {c}"}
    session_id = requests.post(f"{api}/v1/sessions", json={}, headers=entetes, timeout=5).json()["session_id"]
    racine, etape = str(uuid.uuid1()), str(uuid.uuid1())
    spans = [{"span_id": racine, "type": "agent", "nom": "seance", "debut": "2026-12-13T10:00:00Z", "duree_ms": 4000,
              "acteur": "president"},
             {"span_id": etape, "parent_id": racine, "type": "etape", "nom": "tour 1", "debut": "2026-12-13T10:00:01Z",
              "fin": "2026-12-13T10:00:03Z"},
             {"parent_id": etape, "type": "outil", "nom": "recherche_web", "debut": 1797152401.5, "duree_ms": 300,
              "statut": "erreur", "erreur": "HTTP 429"}]
    r = requests.post(f"{api}/v1/traces/{session_id}/spans", json={"spans": spans}, headers=entetes, timeout=5)
    assert r.status_code == 201 and r.json()["enregistres"] == 3
    requests.post(f"{api}/v1/chat/completions", headers=entetes, timeout=5,
                  json={"model": "ceres-flash", "messages": [{"role": "user", "content": "Ouvre le tour 1"}],
                        "metadata": {"session_id": session_id, "span_parent": etape, "acteur": "commissaire-01"}})
    arbre = requests.get(f"{api}/v1/traces/{session_id}", headers=entetes, timeout=5).json()
    assert len(arbre["racines"]) == 1
    tour = arbre["racines"][0]["enfants"][0]
    assert tour["duree_ms"] == 2000
    assert sorted(e["type"] for e in tour["enfants"]) == ["llm", "outil"]
    assert arbre["bilan"]["erreurs"] == 1
    mauvais = requests.post(f"{api}/v1/traces/{session_id}/spans", json={"spans": [{"type": "robot", "nom": "x",
                            "debut": "2026-12-13T10:00:00Z", "duree_ms": 1}]}, headers=entetes, timeout=5)
    assert mauvais.status_code == 400 and "type inconnu" in mauvais.json()["error"]["message"]


def test_texte_des_spans_a_une_duree_de_vie(ctx, cle):
    c = cle("agent-onboarding")
    session_id = Passerelle(ctx).ouvrir_session(c)
    t = traces.Traceur(ctx, session_id, "agent-onboarding")
    with t.outil("lecture", entree="question") as s:
        s.sortie = "réponse"
    ligne = ctx.db.executer("SELECT TTL(entree) AS reste FROM spans_par_session WHERE session_id = ? AND span_id = ?",
                            [session_id, s.span_id]).one()
    assert 0 < ligne.reste <= ctx.config.ttl_prompt
