"""Partie 2, E1 : l'API compatible OpenAI passe par tout le traitement de la passerelle."""

from __future__ import annotations

import json
import time
import uuid

import requests

from aiguilleur.cassandra_db import journal
from aiguilleur.domaine import Demande
from aiguilleur.services.passerelle import Passerelle


def unique(texte: str = "Question") -> str:
    return f"{texte} {uuid.uuid4().hex[:8]}"


def appeler(api: str, cle: str | None, **corps):
    entetes = {"Authorization": f"Bearer {cle}"} if cle else {}
    corps.setdefault("messages", [{"role": "user", "content": unique()}])
    return requests.post(f"{api}/v1/chat/completions", json=corps, headers=entetes, timeout=10)


def test_sante(api):
    r = requests.get(f"{api}/sante", timeout=5)
    assert r.status_code == 200
    assert r.json()["redis"] == r.json()["cassandra"] == "ok"


def test_appel_servi_au_format_openai_puis_cache(ctx, api, cle):
    c, question = cle(), unique("Comment changer mon adresse ?")
    r = appeler(api, c, model="aquilon-moyen", temperature=0, messages=[{"role": "user", "content": question}])
    assert r.status_code == 200, r.text
    corps = r.json()
    assert corps["object"] == "chat.completion" and corps["model"] == "aquilon-moyen"
    assert corps["choices"][0]["message"]["role"] == "assistant" and corps["choices"][0]["message"]["content"]
    assert corps["usage"]["total_tokens"] == corps["usage"]["prompt_tokens"] + corps["usage"]["completion_tokens"]
    a = corps["aiguilleur"]
    assert a["verdict"] == "servi" and r.headers["x-aiguilleur-appel"] == a["appel_id"]
    ligne = journal.lire_appel(ctx.db, uuid.UUID(a["appel_id"]))            # consigné comme un appel ordinaire
    assert ligne is not None and ligne.statut == "ok"
    deuxieme = appeler(api, c, model="aquilon-moyen", temperature=0, messages=[{"role": "user", "content": question}])
    assert deuxieme.json()["aiguilleur"]["verdict"] == "cache"
    assert deuxieme.json()["choices"][0]["message"]["content"] == corps["choices"][0]["message"]["content"]


def test_meme_cache_que_la_ligne_de_commande(ctx, api, cle):
    """Une question seule a la même empreinte par l'API et par la passerelle appelée directement."""
    c, question = cle(), unique("Quels sont vos horaires ?")
    Passerelle(ctx).traiter(Demande(c, question, modele="aquilon-moyen", temperature=0.0, sortie_max=512))
    r = appeler(api, c, model="aquilon-moyen", temperature=0, messages=[{"role": "user", "content": question}])
    assert r.json()["aiguilleur"]["verdict"] == "cache"


def test_routage_automatique_par_tache(api, cle):
    r = appeler(api, cle(), model="auto/resume", temperature=0.7)
    assert r.status_code == 200
    assert r.json()["model"] == "aquilon-moyen" or r.json()["model"] in ("ceres-flash", "aquilon-petit")


def test_temperature_absente_vaut_un_donc_pas_de_cache(api, cle):
    c, messages = cle(), [{"role": "user", "content": unique()}]
    premiers = [appeler(api, c, model="aquilon-petit", messages=messages).json()["aiguilleur"]["verdict"] for _ in range(2)]
    assert premiers == ["servi", "servi"]


def test_flux_sse(api, cle):
    r = appeler(api, cle(), model="aquilon-petit", stream=True)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evenements = [l[6:] for l in r.text.splitlines() if l.startswith("data: ")]
    assert evenements[-1] == "[DONE]"
    morceaux = [json.loads(e) for e in evenements[:-1]]
    assert morceaux[0]["choices"][0]["delta"]["content"]
    assert morceaux[-1]["choices"][0]["finish_reason"] in ("stop", "length")


def test_refus_traduits_en_codes_http(ctx, api, cle):
    assert appeler(api, None).status_code == 401
    r = appeler(api, "oct_cle_qui_n_existe_pas")
    assert r.status_code == 401 and r.json()["error"]["type"] == "authentication_error"
    r = appeler(api, cle(), model="boree-penseur")
    assert r.status_code == 403 and r.json()["error"]["code"] == "modele_non_autorise"
    assert appeler(api, cle(), model="modele-qui-n-existe-pas").status_code in (403, 404)
    assert appeler(api, cle(), messages=[]).status_code == 400
    assert appeler(api, cle(), n=3).status_code == 400
    assert appeler(api, cle(), tools=[{"type": "function"}]).status_code == 400
    r = requests.post(f"{api}/v1/chat/completions", data="pas du json", timeout=5,
                      headers={"Authorization": f"Bearer {cle()}", "Content-Type": "application/json"})
    assert r.status_code == 400


def test_quota_depasse_donne_429_avec_retry_after(ctx, api, cle):
    """prototype-vocal : 30 appels par minute. Le quota est épuisé directement, puis l'API répond 429."""
    c = cle("prototype-vocal")
    if 60 - time.time() % 60 < 3:
        time.sleep(3.1)
    passerelle = Passerelle(ctx)
    for _ in range(30):
        passerelle.traiter(Demande(c, unique(), modele="aquilon-petit", temperature=0.7, sortie_max=10))
    r = appeler(api, c, model="aquilon-petit")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded"
    assert 1 <= int(r.headers["Retry-After"]) <= 60


def test_liste_des_modeles_autorises(api, cle):
    r = requests.get(f"{api}/v1/models", headers={"Authorization": f"Bearer {cle()}"}, timeout=5)
    ids = [m["id"] for m in r.json()["data"]]
    assert {"auto", "auto/dialogue", "aquilon-moyen", "ceres-flash", "aquilon-petit"} <= set(ids)
    assert "boree-penseur" not in ids
    assert requests.get(f"{api}/v1/models", headers={"Authorization": "Bearer inconnue"}, timeout=5).status_code == 401


def test_session_ouverte_appel_trace_puis_session_fermee(ctx, api, cle):
    c = cle("agent-onboarding")
    entetes = {"Authorization": f"Bearer {c}"}
    r = requests.post(f"{api}/v1/sessions", json={"objet": "essai"}, headers=entetes, timeout=5)
    assert r.status_code == 201
    session_id = r.json()["session_id"]
    r = appeler(api, c, model="ceres-flash", metadata={"session_id": session_id, "acteur": "planificateur"})
    assert r.status_code == 200
    trace = requests.get(f"{api}/v1/traces/{session_id}", headers=entetes, timeout=5).json()
    assert trace["bilan"]["llm"] == 1 and trace["racines"][0]["acteur"] == "planificateur"
    assert trace["racines"][0]["appel_id"] == r.json()["aiguilleur"]["appel_id"]
    assert requests.delete(f"{api}/v1/sessions/{session_id}", headers=entetes, timeout=5).status_code == 204
    r = appeler(api, c, model="ceres-flash", metadata={"session_id": session_id})
    assert r.status_code == 409


def test_session_d_une_autre_application(api, cle):
    r = requests.post(f"{api}/v1/sessions", json={}, headers={"Authorization": f"Bearer {cle('agent-onboarding')}"}, timeout=5)
    session_id = r.json()["session_id"]
    autre = {"Authorization": f"Bearer {cle()}"}
    assert requests.get(f"{api}/v1/traces/{session_id}", headers=autre, timeout=5).status_code == 403
