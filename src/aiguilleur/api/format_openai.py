"""Traduction entre le format Chat Completions d'OpenAI et les objets de la passerelle.

Côté requête : `model` désigne un modèle du catalogue, ou `auto` (le moins cher pour la tâche),
ou `auto/<tâche>`. Le champ `metadata`, prévu par l'API d'OpenAI, porte ce qu'Aiguilleur sait
utiliser en plus : `tache`, `session_id`, `acteur`, `span_parent`.

Côté réponse : le corps habituel (`choices`, `usage`) et un objet `aiguilleur` avec l'identifiant
de l'appel dans le journal, le verdict, le coût et la durée passée dans la passerelle.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass

from ..domaine import TACHES, Demande, Reponse

SORTIE_PAR_DEFAUT = 512

# motif de refus de la passerelle -> (statut HTTP, code, message)
REFUS = {
    "cle_inconnue": (401, "invalid_api_key", "clé d'API inconnue"),
    "cle_revoquee": (401, "cle_revoquee", "clé d'API révoquée"),
    "quota_depasse": (429, "rate_limit_exceeded", "quota d'appels par minute atteint pour cette clé"),
    "budget_epuise": (429, "insufficient_quota", "budget mensuel de l'équipe épuisé"),
    "modele_non_autorise": (403, "modele_non_autorise", "modèle non autorisé pour cette application"),
    "modele_inconnu": (404, "model_not_found", "modèle inconnu du catalogue"),
    "aucun_modele": (400, "aucun_modele", "aucun modèle autorisé ne sait faire cette tâche"),
    "session_close": (409, "session_close", "session close ou inconnue"),
    "equipe_inconnue": (400, "equipe_inconnue", "équipe inconnue"),
}
TYPES = {400: "invalid_request_error", 401: "authentication_error", 403: "permission_error",
         404: "not_found_error", 409: "conflict_error", 429: "rate_limit_error", 500: "api_error",
         503: "api_error"}


@dataclass
class ErreurRequete(Exception):
    statut: int
    code: str
    message: str
    param: str | None = None


def corps_d_erreur(statut: int, code: str, message: str, param: str | None = None, **plus) -> dict:
    corps = {"error": {"message": message, "type": TYPES.get(statut, "api_error"), "code": code, "param": param}}
    if plus:
        corps["aiguilleur"] = plus
    return corps


def _contenu(message: dict) -> str:
    """Le texte d'un message : une chaîne, ou une liste de parties dont on garde le texte."""
    contenu = message.get("content")
    if contenu is None:
        return ""
    if isinstance(contenu, str):
        return contenu
    if isinstance(contenu, list):
        return " ".join(p.get("text", "") for p in contenu if isinstance(p, dict) and p.get("type") == "text")
    return str(contenu)


def texte_de_la_conversation(messages: list[dict]) -> str:
    """La version texte d'une conversation : ce qui sert au calcul de l'empreinte et au journal.

    Une question seule reste telle quelle, de sorte qu'elle partage le cache avec la ligne de commande.
    """
    if len(messages) == 1 and messages[0].get("role") == "user":
        return _contenu(messages[0])
    return "\n".join(f"{m.get('role', 'user')} : {_contenu(m)}" for m in messages)


def _uuid(valeur, champ: str) -> uuid.UUID | None:
    if valeur in (None, ""):
        return None
    try:
        return uuid.UUID(str(valeur))
    except ValueError:
        raise ErreurRequete(400, "invalid_value", f"metadata.{champ} n'est pas un identifiant valide", f"metadata.{champ}") from None


def demande_depuis_requete(corps: dict, cle: str) -> Demande:
    if not isinstance(corps, dict):
        raise ErreurRequete(400, "invalid_json", "le corps doit être un objet JSON")
    messages = corps.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        raise ErreurRequete(400, "invalid_value", "messages : une liste non vide de messages est attendue", "messages")
    if corps.get("tools") or corps.get("functions"):
        raise ErreurRequete(400, "unsupported", "les appels d'outils ne passent pas encore par la passerelle", "tools")
    if int(corps.get("n") or 1) != 1:
        raise ErreurRequete(400, "unsupported", "n > 1 n'est pas pris en charge", "n")
    metadonnees = corps.get("metadata") or {}
    if not isinstance(metadonnees, dict):
        raise ErreurRequete(400, "invalid_value", "metadata doit être un objet", "metadata")
    modele = corps.get("model") or "auto"
    tache = str(metadonnees.get("tache") or "dialogue")
    if modele == "auto" or modele.startswith("auto/"):
        tache = modele.split("/", 1)[1] if "/" in modele else tache
        modele = None
    if tache not in TACHES:
        raise ErreurRequete(400, "invalid_value", f"tâche inconnue : {tache} (choix : {', '.join(TACHES)})", "model")
    try:
        sortie = int(corps.get("max_completion_tokens") or corps.get("max_tokens") or SORTIE_PAR_DEFAUT)
        temperature = float(corps["temperature"]) if corps.get("temperature") is not None else 1.0
    except (TypeError, ValueError):
        raise ErreurRequete(400, "invalid_value", "max_tokens et temperature doivent être des nombres") from None
    if sortie < 1:
        raise ErreurRequete(400, "invalid_value", "max_tokens doit être positif", "max_tokens")
    session_id = _uuid(metadonnees.get("session_id"), "session_id")
    return Demande(cle=cle, prompt=texte_de_la_conversation(messages), modele=modele, tache=tache,
                   temperature=temperature, sortie_max=sortie, session_id=session_id,
                   acteur=metadonnees.get("acteur") or None, messages=messages,
                   tracer=session_id is not None, span_parent=_uuid(metadonnees.get("span_parent"), "span_parent"))


def informations(rep: Reponse) -> dict:
    """L'objet `aiguilleur` joint à chaque réponse."""
    return {"appel_id": str(rep.appel_id) if rep.appel_id else None, "verdict": rep.verdict,
            "fournisseur": rep.fournisseur_id, "cout_eur": str(rep.cout), "passerelle_ms": round(rep.passerelle_ms, 2),
            "latence_fournisseur_ms": rep.latence_ms, "essais": rep.essais, "quota_restant": rep.quota_restant,
            "budget_restant_eur": str(rep.budget_restant) if rep.budget_restant is not None else None}


def _fin(rep: Reponse, d: Demande) -> str:
    return "length" if rep.tokens_sortie >= d.sortie_max else "stop"


def reponse_openai(rep: Reponse, d: Demande) -> dict:
    return {
        "id": f"chatcmpl-{rep.appel_id.hex}", "object": "chat.completion", "created": int(time.time()),
        "model": rep.modele_servi,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": rep.texte}, "finish_reason": _fin(rep, d)}],
        "usage": {"prompt_tokens": rep.tokens_entree, "completion_tokens": rep.tokens_sortie,
                  "total_tokens": rep.tokens_entree + rep.tokens_sortie},
        "aiguilleur": informations(rep),
    }


def flux_sse(rep: Reponse, d: Demande):
    """Réponse en flux (`stream: true`) : le texte arrive en un seul morceau, puis la fin et [DONE].

    Les fournisseurs (simulés ou réels) répondent d'un bloc ; le flux garde la forme attendue par les
    clients qui le demandent.
    """
    base = {"id": f"chatcmpl-{rep.appel_id.hex}", "object": "chat.completion.chunk", "created": int(time.time()),
            "model": rep.modele_servi}
    morceaux = [
        {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": rep.texte}, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": _fin(rep, d)}],
         "usage": {"prompt_tokens": rep.tokens_entree, "completion_tokens": rep.tokens_sortie,
                   "total_tokens": rep.tokens_entree + rep.tokens_sortie},
         "aiguilleur": informations(rep)},
    ]
    for morceau in morceaux:
        yield f"data: {json.dumps(morceau, ensure_ascii=False)}\n\n".encode()
    yield b"data: [DONE]\n\n"
