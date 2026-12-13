"""Traces d'agents : l'arbre des étapes, des appels de modèle et des appels d'outils d'une exécution.

Une exécution est une session de la passerelle. Chaque unité de travail est un span : il a un
parent (sauf la racine), un type, un début et une durée. Pendant l'exécution, un span ouvert est
noté dans Redis ; à sa fin, il est écrit dans Cassandra et retiré de Redis.

    with Traceur(ctx, session_id, app_id) as traceur:            # (ou sans « with »)
        with traceur.span("agent", "agent-support"):
            with traceur.etape("chercher dans la documentation"):
                with traceur.outil("recherche_documentaire", entree=question) as s:
                    s.sortie = …
                reponse = traceur.appeler(passerelle, Demande(cle, prompt, …))   # span « llm » écrit par la passerelle

Une application qui appelle l'API HTTP envoie ses spans terminés (POST /v1/traces/<session>/spans) et
passe `metadata.session_id` et `metadata.span_parent` à ses appels de modèle.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterator

from ..cassandra_db import traces as traces_c
from ..connexions import Contexte
from ..domaine import Demande, Reponse, maintenant, nouvel_identifiant
from ..redis_db import traces as traces_r

TYPES = ("agent", "etape", "llm", "outil")
STATUTS = ("ok", "erreur", "refuse", "en_cours")
LONGUEUR_TEXTE = 2000


@dataclass
class Span:
    session_id: uuid.UUID
    span_id: uuid.UUID
    parent_id: uuid.UUID | None
    type: str
    nom: str
    debut: datetime
    acteur: str | None = None
    statut: str = "ok"
    duree_ms: int = 0
    appel_id: uuid.UUID | None = None
    modele: str | None = None
    tokens: int = 0
    cout: Decimal = Decimal(0)
    erreur: str | None = None
    attributs: dict[str, str] = field(default_factory=dict)
    entree: str | None = None
    sortie: str | None = None

    @classmethod
    def depuis_ligne(cls, ligne) -> "Span":
        debut = ligne.debut.replace(tzinfo=timezone.utc) if ligne.debut.tzinfo is None else ligne.debut
        return cls(ligne.session_id, ligne.span_id, ligne.parent_id, ligne.type, ligne.nom, debut, ligne.acteur,
                   ligne.statut, ligne.duree_ms or 0, ligne.appel_id, ligne.modele, ligne.tokens or 0,
                   ligne.cout or Decimal(0), ligne.erreur, dict(ligne.attributs or {}), ligne.entree, ligne.sortie)

    def en_dict(self) -> dict:
        return {"span_id": str(self.span_id), "parent_id": str(self.parent_id) if self.parent_id else None,
                "type": self.type, "nom": self.nom, "acteur": self.acteur, "statut": self.statut,
                "debut": self.debut.isoformat(), "duree_ms": self.duree_ms,
                "appel_id": str(self.appel_id) if self.appel_id else None, "modele": self.modele,
                "tokens": self.tokens, "cout_eur": str(self.cout), "erreur": self.erreur, "attributs": self.attributs,
                "entree": self.entree, "sortie": self.sortie}


def ouvrir(ctx: Contexte, s: Span) -> None:
    traces_r.ouvrir_span(ctx.r, ctx.cles, s.session_id, s.span_id,
                         {"parent_id": str(s.parent_id) if s.parent_id else None, "type": s.type, "nom": s.nom,
                          "acteur": s.acteur, "debut": s.debut.isoformat()}, ctx.config.ttl_session)


def enregistrer(ctx: Contexte, s: Span, app_id: str | None = None) -> int:
    """Écrit un span terminé dans Cassandra, puis le retire des spans ouverts dans Redis."""
    s.entree = s.entree[:LONGUEUR_TEXTE] if s.entree else s.entree
    s.sortie = s.sortie[:LONGUEUR_TEXTE] if s.sortie else s.sortie
    ecritures = traces_c.ecrire_span(ctx.db, s, ctx.config.ttl_prompt, app_id)
    traces_r.clore_span(ctx.r, ctx.cles, s.session_id, s.span_id, s.type, s.nom, s.duree_ms, s.statut,
                        s.debut.date().isoformat())
    return ecritures


def span_d_un_appel(d: Demande, rep: Reponse, debut: datetime, duree_ms: int) -> Span:
    """Le span « llm » d'un appel passé par la passerelle dans une session tracée."""
    statut = {"servi": "ok", "cache": "ok", "refuse": "refuse", "erreur": "erreur"}[rep.verdict]
    return Span(d.session_id, nouvel_identifiant(debut), d.span_parent, "llm",
                rep.modele_servi or d.modele or f"auto/{d.tache}", debut, d.acteur, statut, duree_ms, rep.appel_id,
                rep.modele_servi, rep.tokens_entree + rep.tokens_sortie, rep.cout,
                None if rep.accepte else (rep.motif or rep.verdict),
                {"verdict": rep.verdict, "tache": d.tache, "latence_fournisseur_ms": str(rep.latence_ms),
                 **({"fournisseur": rep.fournisseur_id} if rep.fournisseur_id else {})},
                d.prompt, rep.texte or None)


class Traceur:
    """Enregistre les spans d'une exécution. Les spans s'imbriquent comme les blocs `with`."""

    def __init__(self, ctx: Contexte, session_id: uuid.UUID, app_id: str):
        self.ctx, self.session_id, self.app_id = ctx, session_id, app_id
        self._pile: list[Span] = []

    @property
    def courant(self) -> Span | None:
        return self._pile[-1] if self._pile else None

    @contextmanager
    def span(self, type_: str, nom: str, acteur: str | None = None, entree: str | None = None,
             **attributs: str) -> Iterator[Span]:
        if type_ not in TYPES:
            raise ValueError(f"type de span inconnu : {type_}")
        parent = self.courant
        debut = maintenant()
        s = Span(self.session_id, nouvel_identifiant(debut), parent.span_id if parent else None, type_, nom, debut,
                 acteur or (parent.acteur if parent else None), entree=entree,
                 attributs={k: str(v) for k, v in attributs.items()})
        ouvrir(self.ctx, s)
        self._pile.append(s)
        chrono = time.perf_counter()
        try:
            yield s
        except Exception as erreur:
            s.statut, s.erreur = "erreur", (str(erreur) or type(erreur).__name__)[:200]
            raise
        finally:
            self._pile.pop()
            s.duree_ms = int((time.perf_counter() - chrono) * 1000)
            enregistrer(self.ctx, s, self.app_id)

    def etape(self, nom: str, acteur: str | None = None, **attributs: str):
        return self.span("etape", nom, acteur, **attributs)

    def outil(self, nom: str, entree: str | None = None, **attributs: str):
        return self.span("outil", nom, entree=entree, **attributs)

    def appeler(self, passerelle, d: Demande) -> Reponse:
        """Un appel de modèle rattaché au span courant : la passerelle écrit le span « llm »."""
        d.session_id, d.tracer = self.session_id, True
        d.span_parent = self.courant.span_id if self.courant else None
        d.acteur = d.acteur or (self.courant.acteur if self.courant else None)
        return passerelle.traiter(d)


# --- relecture ------------------------------------------------------------------------------------

@dataclass
class Noeud:
    span: Span
    profondeur: int = 0
    enfants: list["Noeud"] = field(default_factory=list)
    dernier: bool = True              # dernier enfant de son parent (pour dessiner l'arbre)
    lignee: tuple[bool, ...] = ()     # pour chaque ancêtre : était-il le dernier de sa fratrie ?


def lire_spans(ctx: Contexte, session_id: uuid.UUID) -> list[Span]:
    """Les spans terminés (Cassandra) et ceux encore ouverts (Redis), par instant de début."""
    spans = [Span.depuis_ligne(l) for l in traces_c.spans_de_la_session(ctx.db, session_id)]
    connus = {s.span_id for s in spans}
    for span_id, r in traces_r.ouverts(ctx.r, ctx.cles, session_id).items():
        identifiant = uuid.UUID(span_id)
        if identifiant in connus:
            continue
        debut = datetime.fromisoformat(r["debut"])
        spans.append(Span(session_id, identifiant, uuid.UUID(r["parent_id"]) if r.get("parent_id") else None,
                          r["type"], r["nom"], debut, r.get("acteur"), "en_cours",
                          int((maintenant() - debut).total_seconds() * 1000)))
    return sorted(spans, key=lambda s: (s.debut, s.span_id.time))


def arbre(spans: list[Span]) -> list[Noeud]:
    """Reconstruit l'arbre à partir des liens parent_id. Un span dont le parent manque devient une racine."""
    noeuds = {s.span_id: Noeud(s) for s in spans}
    racines = []
    for s in spans:
        parent = noeuds.get(s.parent_id) if s.parent_id else None
        (parent.enfants if parent else racines).append(noeuds[s.span_id])

    def numeroter(liste: list[Noeud], profondeur: int, lignee: tuple[bool, ...]) -> None:
        for i, n in enumerate(liste):
            n.profondeur, n.dernier, n.lignee = profondeur, i == len(liste) - 1, lignee
            numeroter(n.enfants, profondeur + 1, lignee + (n.dernier,))
    numeroter(racines, 0, ())
    return racines


def a_plat(racines: list[Noeud]) -> list[Noeud]:
    """Parcours en profondeur : l'ordre d'affichage de l'arbre."""
    resultat = []
    for n in racines:
        resultat.append(n)
        resultat.extend(a_plat(n.enfants))
    return resultat


def branche(n: Noeud) -> str:
    """Le dessin de l'arbre devant le nom d'un span : « │  ├─ », « └─ »…"""
    if n.profondeur == 0:
        return ""
    return "".join("   " if fin else "│  " for fin in n.lignee[1:]) + ("└─ " if n.dernier else "├─ ")


def bilan(spans: list[Span]) -> dict:
    if not spans:
        return {"spans": 0, "duree_ms": 0, "llm": 0, "outils": 0, "erreurs": 0, "tokens": 0, "cout": Decimal(0)}
    debut = min(s.debut for s in spans)
    fin = max(s.debut + timedelta(milliseconds=s.duree_ms) for s in spans)
    return {"spans": len(spans), "duree_ms": int((fin - debut).total_seconds() * 1000),
            "llm": sum(s.type == "llm" for s in spans), "outils": sum(s.type == "outil" for s in spans),
            "erreurs": sum(s.statut in ("erreur", "refuse") for s in spans),
            "tokens": sum(s.tokens for s in spans if s.type == "llm"),
            "cout": sum((s.cout for s in spans if s.type == "llm"), Decimal(0))}


# --- spans reçus par l'API ------------------------------------------------------------------------

class SpanInvalide(ValueError):
    pass


def _instant(valeur, champ: str) -> datetime:
    if isinstance(valeur, (int, float)):
        return datetime.fromtimestamp(valeur, tz=timezone.utc)
    try:
        instant = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
    except ValueError:
        raise SpanInvalide(f"{champ} : instant illisible ({valeur!r})") from None
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


def span_depuis_json(session_id: uuid.UUID, d: dict) -> Span:
    """Un span terminé envoyé par une application (voir docs/partie2.md pour le format)."""
    if not isinstance(d, dict):
        raise SpanInvalide("chaque span doit être un objet")
    for champ in ("type", "nom", "debut"):
        if champ not in d:
            raise SpanInvalide(f"champ « {champ} » manquant")
    if d["type"] not in TYPES:
        raise SpanInvalide(f"type inconnu : {d['type']} (choix : {', '.join(TYPES)})")
    statut = d.get("statut", "ok")
    if statut not in STATUTS[:3]:
        raise SpanInvalide(f"statut inconnu : {statut}")
    debut = _instant(d["debut"], "debut")
    if "duree_ms" in d:
        duree = int(d["duree_ms"])
    elif "fin" in d:
        duree = int((_instant(d["fin"], "fin") - debut).total_seconds() * 1000)
    else:
        raise SpanInvalide("« duree_ms » ou « fin » attendu")

    def identifiant(champ: str) -> uuid.UUID | None:
        if not d.get(champ):
            return None
        try:
            return uuid.UUID(str(d[champ]))
        except ValueError:
            raise SpanInvalide(f"{champ} : identifiant invalide") from None
    try:
        cout = Decimal(str(d.get("cout_eur", "0")))
    except InvalidOperation:
        raise SpanInvalide("cout_eur illisible") from None
    return Span(session_id, identifiant("span_id") or nouvel_identifiant(debut), identifiant("parent_id"), d["type"],
                str(d["nom"])[:200], debut, d.get("acteur"), statut, max(0, duree), identifiant("appel_id"),
                d.get("modele"), int(d.get("tokens", 0)), cout, d.get("erreur"),
                {str(k): str(v) for k, v in (d.get("attributs") or {}).items()}, d.get("entree"), d.get("sortie"))
