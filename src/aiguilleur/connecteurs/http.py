"""Appels HTTP aux fournisseurs : Chat Completions (OpenAI et compatibles) et Messages (Anthropic).

Chaque échec (clé absente, délai dépassé, réponse 4xx ou 5xx, réponse illisible) devient une
`ErreurFournisseur` au message court : c'est ce qui finit dans la trace et dans le journal, jamais
la clé ni le corps complet de la réponse.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import requests

from ..domaine import Modele
from ..empreintes import compter_tokens
from ..simulation.fournisseurs import ErreurFournisseur, ResultatFournisseur

PROTOCOLES = ("openai", "anthropic")
VERSION_ANTHROPIC = "2023-06-01"


@dataclass(frozen=True)
class ReglageFournisseur:
    """Un fournisseur réel tel que le décrit le fichier de réglages (voir config/connecteurs.exemple.toml)."""
    fournisseur_id: str
    nom: str
    protocole: str                    # 'openai' | 'anthropic'
    adresse: str                      # racine de l'API, ex. https://api.openai.com/v1
    variable_cle: str                 # nom de la variable d'environnement qui porte la clé
    region: str = ""
    site: str = ""
    delai: float = 60.0               # secondes avant d'abandonner un appel
    modeles: dict[str, str] = field(default_factory=dict)   # modele_id du catalogue -> nom chez le fournisseur
    champ_sortie: str = "max_tokens"  # OpenAI, pour ses modèles récents : max_completion_tokens
    envoyer_temperature: bool = True  # certains modèles de raisonnement n'acceptent que la valeur par défaut


def messages_de(prompt: str, messages: list[dict] | None) -> list[dict]:
    """La conversation à envoyer : celle reçue par l'API, sinon le prompt comme unique message."""
    return messages or [{"role": "user", "content": prompt}]


def _extrait(reponse: requests.Response) -> str:
    """Le message d'erreur d'un fournisseur, raccourci (les deux protocoles le rangent dans error.message)."""
    try:
        corps = reponse.json()
        message = (corps.get("error") or {}).get("message") or corps.get("message") or ""
    except ValueError:
        message = reponse.text
    return " ".join(str(message).split())[:120]


class Connecteur:
    """Appelle un fournisseur réel. La clé est lue une fois, à la construction ; elle n'est jamais journalisée."""

    def __init__(self, reglage: ReglageFournisseur, cle: str | None):
        if reglage.protocole not in PROTOCOLES:
            raise ValueError(f"protocole inconnu pour {reglage.fournisseur_id} : {reglage.protocole}")
        self.reglage = reglage
        self.cle = cle or None

    def nom_chez_le_fournisseur(self, m: Modele) -> str:
        return self.reglage.modeles.get(m.modele_id, m.modele_id)

    def appeler(self, m: Modele, prompt: str, sortie_max: int, temperature: float,
                tokens_contexte: int = 0, messages: list[dict] | None = None) -> ResultatFournisseur:
        r = self.reglage
        if not self.cle:
            raise ErreurFournisseur(f"clé absente : variable {r.variable_cle} non définie")
        conversation = messages_de(prompt, messages)
        if r.protocole == "openai":
            url = r.adresse.rstrip("/") + "/chat/completions"
            entetes = {"Authorization": f"Bearer {self.cle}"}
            corps = {"model": self.nom_chez_le_fournisseur(m), "messages": conversation, r.champ_sortie: sortie_max}
        else:
            url = r.adresse.rstrip("/") + "/messages"
            entetes = {"x-api-key": self.cle, "anthropic-version": VERSION_ANTHROPIC}
            systeme = "\n\n".join(str(x["content"]) for x in conversation if x.get("role") == "system")
            corps = {"model": self.nom_chez_le_fournisseur(m), "max_tokens": sortie_max,
                     "messages": [x for x in conversation if x.get("role") in ("user", "assistant")]}
            if systeme:
                corps["system"] = systeme
        if r.envoyer_temperature:
            corps["temperature"] = temperature
        debut = time.perf_counter()
        try:
            reponse = requests.post(url, json=corps, headers=entetes, timeout=r.delai)
        except requests.Timeout:
            raise ErreurFournisseur(f"délai dépassé ({r.delai:g} s) chez {r.fournisseur_id}") from None
        except requests.RequestException as erreur:
            raise ErreurFournisseur(f"{r.fournisseur_id} injoignable ({type(erreur).__name__})") from None
        duree_ms = int((time.perf_counter() - debut) * 1000)
        if reponse.status_code >= 400:
            raise ErreurFournisseur(f"{reponse.status_code} : {_extrait(reponse) or 'sans message'}")
        try:
            donnees = reponse.json()
            if r.protocole == "openai":
                texte = donnees["choices"][0]["message"]["content"] or ""
                usage = donnees.get("usage") or {}
                entree, sortie = usage.get("prompt_tokens"), usage.get("completion_tokens")
            else:
                texte = "".join(b.get("text", "") for b in donnees["content"] if b.get("type") == "text")
                usage = donnees.get("usage") or {}
                entree, sortie = usage.get("input_tokens"), usage.get("output_tokens")
        except (ValueError, KeyError, IndexError, TypeError):
            raise ErreurFournisseur(f"réponse illisible de {r.fournisseur_id}") from None
        # Le fournisseur compte les tokens ; à défaut (certains serveurs compatibles), on les estime.
        entree = int(entree) if entree is not None else compter_tokens(prompt) + tokens_contexte
        sortie = int(sortie) if sortie is not None else compter_tokens(texte)
        return ResultatFournisseur(texte, entree, sortie, duree_ms)
