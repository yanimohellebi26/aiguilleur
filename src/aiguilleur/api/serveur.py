"""Serveur HTTP de la passerelle (Starlette, servi par uvicorn).

    POST   /v1/chat/completions          appel de modèle, format OpenAI (flux SSE si stream: true)
    GET    /v1/models                    modèles autorisés pour la clé, plus « auto » et « auto/<tâche> »
    POST   /v1/sessions                  ouvre une session d'agent ; renvoie son identifiant
    DELETE /v1/sessions/<id>             ferme une session
    POST   /v1/traces/<session>/spans    spans terminés envoyés par l'application
    GET    /v1/traces/<session>          arbre de la trace (JSON)
    GET    /sante                        état des deux bases

La clé d'API va dans l'en-tête `Authorization: Bearer <clé>`. Chaque requête est traitée dans un fil
du serveur, avec ses propres objets Passerelle et fournisseurs ; la connexion à Cassandra et le
client Redis, eux, sont partagés (les deux pilotes le permettent).
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ..connecteurs import registre
from ..connexions import Contexte, ouvrir
from ..domaine import TACHES
from ..empreintes import empreinte_cle
from ..redis_db import sessions
from ..services import consultation, traces
from ..services.passerelle import Passerelle
from . import format_openai as F

ENTETE_APPEL, ENTETE_VERDICT = "x-aiguilleur-appel", "x-aiguilleur-verdict"


def _erreur(statut: int, code: str, message: str, param: str | None = None, entetes: dict | None = None,
            **plus) -> JSONResponse:
    return JSONResponse(F.corps_d_erreur(statut, code, message, param, **plus), status_code=statut, headers=entetes)


def _cle(request: Request) -> str | None:
    entete = request.headers.get("authorization", "")
    if entete.lower().startswith("bearer "):
        return entete[7:].strip() or None
    return request.headers.get("x-api-key") or None


def creer_application(ctx: Contexte | None = None, connecteurs: dict | None = None, attendre: bool = False,
                      acceleration: float = 20.0) -> Starlette:
    """L'application ASGI. Sans contexte fourni, elle ouvre ses connexions au démarrage (une par processus).

    `attendre` : les fournisseurs simulés attendent réellement leur durée (÷ `acceleration`).
    """
    etat: dict = {}

    @asynccontextmanager
    async def cycle_de_vie(app):
        etat["ctx"] = ctx or ouvrir()
        etat["connecteurs"] = registre.connecteurs() if connecteurs is None else connecteurs
        yield
        if ctx is None:
            etat["ctx"].fermer()

    def passerelle() -> Passerelle:
        c = etat["ctx"]
        return Passerelle(c, registre.FournisseursMixtes(c, etat["connecteurs"], attendre, acceleration))

    def profil(cle: str) -> dict:
        p, _ = consultation.profil_de_la_cle(etat["ctx"], empreinte_cle(cle))
        return p

    def refus_de_cle(p: dict) -> JSONResponse | None:
        if p.get("statut") == "inconnue":
            return _erreur(401, "invalid_api_key", "clé d'API inconnue")
        if p.get("statut") != "active":
            return _erreur(401, "cle_revoquee", "clé d'API révoquée")
        return None

    # --- appel de modèle -------------------------------------------------------------------------

    async def chat_completions(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente (en-tête Authorization: Bearer <clé>)")
        try:
            corps = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _erreur(400, "invalid_json", "le corps de la requête n'est pas du JSON")
        try:
            d = F.demande_depuis_requete(corps, cle)
        except F.ErreurRequete as e:
            return _erreur(e.statut, e.code, e.message, e.param)
        rep = await run_in_threadpool(passerelle().traiter, d)
        entetes = {ENTETE_VERDICT: rep.verdict}
        if rep.appel_id:
            entetes[ENTETE_APPEL] = str(rep.appel_id)
        if rep.verdict == "refuse":
            statut, code, message = F.REFUS.get(rep.motif, (400, rep.motif, rep.motif))
            if rep.motif == "quota_depasse":
                fenetre = etat["ctx"].config.fenetre_quota
                entetes["Retry-After"] = str(max(1, int(fenetre - time.time() % fenetre)))
            return _erreur(statut, code, message, entetes=entetes, motif=rep.motif)
        if rep.verdict == "erreur":
            return _erreur(503, "fournisseurs_indisponibles", rep.motif, entetes=entetes, **F.informations(rep))
        if corps.get("stream"):
            return StreamingResponse(F.flux_sse(rep, d), media_type="text/event-stream", headers=entetes)
        return JSONResponse(F.reponse_openai(rep, d), headers=entetes)

    async def modeles(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente")

        def lister():
            p = profil(cle)
            refus = refus_de_cle(p)
            if refus:
                return refus
            c = etat["ctx"]
            liste = [{"id": "auto", "object": "model", "owned_by": "aiguilleur", "created": 0}]
            liste += [{"id": f"auto/{t}", "object": "model", "owned_by": "aiguilleur", "created": 0} for t in TACHES]
            for modele_id in sorted(c.r.smembers(c.cles.app_modeles(p["app_id"]))):
                m, _ = consultation.fiche_modele(c, modele_id)
                if m is not None:
                    liste.append({"id": m.modele_id, "object": "model", "created": 0, "owned_by": m.fournisseur_id,
                                  "aiguilleur": {"statut": m.statut, "taches": sorted(m.taches),
                                                 "prix_entree_eur": str(m.tarif.prix_entree),
                                                 "prix_sortie_eur": str(m.tarif.prix_sortie),
                                                 "nature": "réel" if m.fournisseur_id in etat["connecteurs"] else "simulé"}})
            return JSONResponse({"object": "list", "data": liste})
        return await run_in_threadpool(lister)

    # --- sessions et traces ------------------------------------------------------------------------

    async def ouvrir_session(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente")
        try:
            corps = await request.json() if await request.body() else {}
        except json.JSONDecodeError:
            return _erreur(400, "invalid_json", "le corps de la requête n'est pas du JSON")
        objet = (corps or {}).get("objet")
        try:
            session_id = await run_in_threadpool(passerelle().ouvrir_session, cle, objet)
        except PermissionError:
            return _erreur(401, "invalid_api_key", "clé inconnue ou révoquée")
        return JSONResponse({"session_id": str(session_id), "expire_apres_inactivite_s": etat["ctx"].config.ttl_session},
                            status_code=201)

    def session_de_la_cle(cle: str, texte: str) -> tuple[uuid.UUID | None, JSONResponse | None]:
        """Vérifie la clé et que la session appartient à son application (état Redis, sinon trace existante)."""
        p = profil(cle)
        refus = refus_de_cle(p)
        if refus:
            return None, refus
        try:
            session_id = uuid.UUID(texte)
        except ValueError:
            return None, _erreur(400, "invalid_value", "identifiant de session invalide")
        etat_session = sessions.lire(etat["ctx"].r, etat["ctx"].cles, session_id)
        if etat_session and etat_session.get("app_id") != p["app_id"]:
            return None, _erreur(403, "session_etrangere", "cette session appartient à une autre application")
        return session_id, None

    async def fermer_session(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente")

        def fermer():
            session_id, refus = session_de_la_cle(cle, request.path_params["session"])
            if refus:
                return refus
            sessions.fermer(etat["ctx"].r, etat["ctx"].cles, session_id)
            return Response(status_code=204)
        return await run_in_threadpool(fermer)

    async def recevoir_spans(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente")
        try:
            corps = await request.json()
        except json.JSONDecodeError:
            return _erreur(400, "invalid_json", "le corps de la requête n'est pas du JSON")

        def enregistrer():
            session_id, refus = session_de_la_cle(cle, request.path_params["session"])
            if refus:
                return refus
            liste = corps.get("spans") if isinstance(corps, dict) else None
            if not isinstance(liste, list) or not liste:
                return _erreur(400, "invalid_value", "« spans » : une liste non vide est attendue", "spans")
            try:
                recus = [traces.span_depuis_json(session_id, s) for s in liste]
            except traces.SpanInvalide as e:
                return _erreur(400, "span_invalide", str(e), "spans")
            app_id = profil(cle)["app_id"]
            for s in recus:
                traces.enregistrer(etat["ctx"], s, app_id)
            return JSONResponse({"enregistres": len(recus), "span_ids": [str(s.span_id) for s in recus]}, status_code=201)
        return await run_in_threadpool(enregistrer)

    async def lire_trace(request: Request):
        cle = _cle(request)
        if not cle:
            return _erreur(401, "missing_api_key", "clé d'API absente")

        def lire():
            session_id, refus = session_de_la_cle(cle, request.path_params["session"])
            if refus:
                return refus
            spans = traces.lire_spans(etat["ctx"], session_id)

            def en_json(n: traces.Noeud) -> dict:
                return {**n.span.en_dict(), "enfants": [en_json(e) for e in n.enfants]}
            b = traces.bilan(spans)
            return JSONResponse({"session_id": str(session_id), "bilan": {**b, "cout": str(b["cout"])},
                                 "racines": [en_json(n) for n in traces.arbre(spans)]})
        return await run_in_threadpool(lire)

    async def sante(request: Request):
        def verifier():
            c = etat["ctx"]
            resultat = {"statut": "ok", "keyspace": c.config.keyspace,
                        "connecteurs": sorted(etat["connecteurs"])}
            try:
                c.r.ping()
                resultat["redis"] = "ok"
            except Exception as e:                     # noqa: BLE001 — on rapporte l'état, quel qu'il soit
                resultat["redis"], resultat["statut"] = f"erreur : {type(e).__name__}", "degrade"
            try:
                c.db.executer_brut("SELECT release_version FROM system.local").one()
                resultat["cassandra"] = "ok"
            except Exception as e:                     # noqa: BLE001
                resultat["cassandra"], resultat["statut"] = f"erreur : {type(e).__name__}", "degrade"
            return JSONResponse(resultat, status_code=200 if resultat["statut"] == "ok" else 503)
        return await run_in_threadpool(verifier)

    return Starlette(routes=[
        Route("/v1/chat/completions", chat_completions, methods=["POST"]),
        Route("/v1/models", modeles, methods=["GET"]),
        Route("/v1/sessions", ouvrir_session, methods=["POST"]),
        Route("/v1/sessions/{session}", fermer_session, methods=["DELETE"]),
        Route("/v1/traces/{session}/spans", recevoir_spans, methods=["POST"]),
        Route("/v1/traces/{session}", lire_trace, methods=["GET"]),
        Route("/sante", sante, methods=["GET"]),
    ], lifespan=cycle_de_vie)


def application_depuis_environnement() -> Starlette:
    """Fabrique appelée par uvicorn dans chaque processus (./aiguilleur serveur --travailleurs N)."""
    import os
    attendre = os.environ.get("AIGUILLEUR_SERVEUR_ATTENDRE", "non") == "oui"
    return creer_application(attendre=attendre)
