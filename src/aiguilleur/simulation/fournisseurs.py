"""Fournisseurs de LLM simulés.

Aucun modèle n'est réellement appelé : la réponse, sa longueur et sa durée sont tirées de
l'empreinte de la requête. La même requête à température nulle produit donc toujours la même
réponse, ce qui rend les scénarios et les mesures reproductibles.
"""

from __future__ import annotations

import hashlib
import random
import threading
import time
from dataclasses import dataclass

from ..connexions import Contexte
from ..domaine import Modele
from ..empreintes import compter_tokens
from ..redis_db import fournisseurs as sante

PHRASES = (
    "Voici une réponse structurée à la question posée.",
    "Le premier point à retenir concerne le contexte fourni.",
    "On distingue ensuite deux cas selon les contraintes indiquées.",
    "Dans le cas général, la démarche recommandée reste la même.",
    "Un exemple concret permet de vérifier le raisonnement.",
    "En résumé, la solution proposée répond au besoin exprimé.",
)


class ErreurFournisseur(Exception):
    """Le fournisseur n'a pas répondu (panne, surcharge, délai dépassé)."""


@dataclass
class ResultatFournisseur:
    texte: str
    tokens_entree: int
    tokens_sortie: int
    latence_ms: int


def duree_simulee(m: Modele, tokens_sortie: int, alea: float) -> int:
    """Durée d'un appel : un délai fixe, puis un temps par token produit, plus long pour les gros modèles."""
    return int(120 + tokens_sortie * (5 + m.qualite / 9) * (0.8 + 0.5 * alea))


class FournisseursSimules:
    def __init__(self, ctx: Contexte, attendre: bool = False, acceleration: float = 20.0):
        self.ctx = ctx
        self.attendre = attendre              # True : la passerelle attend réellement (interface de démonstration)
        self.acceleration = acceleration      # … mais `acceleration` fois moins longtemps
        self.appels = 0
        self._fil = threading.local()

    @property
    def attente_cumulee(self) -> float:
        """Secondes réellement attendues par le fil courant, que la passerelle retranche de sa propre durée.

        Compter fil par fil : des appels simultanés partagent le même objet, et l'un ne doit pas retrancher
        l'attente d'un autre (sinon le temps de la passerelle sort trop petit, voire négatif)."""
        return getattr(self._fil, "valeur", 0.0)

    @attente_cumulee.setter
    def attente_cumulee(self, valeur: float) -> None:
        self._fil.valeur = valeur

    def nature(self, m: Modele) -> str:
        """« simulé » ici ; un connecteur vers un vrai fournisseur répond « réel » (voir connecteurs/)."""
        return "simulé"

    def appeler(self, m: Modele, prompt: str, sortie_max: int, temperature: float,
                tokens_contexte: int = 0, messages: list[dict] | None = None) -> ResultatFournisseur:
        """`messages` (conversation au format OpenAI) ne sert qu'aux vrais fournisseurs : la simulation s'en tient au texte."""
        self.appels += 1
        if sante.en_panne(self.ctx.r, self.ctx.cles, m.fournisseur_id):
            raise ErreurFournisseur(f"503 : {m.fournisseur_id} ne répond pas")
        graine = hashlib.sha256(f"{m.modele_id}|{prompt}".encode("utf-8")).digest()
        tirage = random.Random(graine if temperature == 0 else f"{graine.hex()}|{time.time_ns()}")
        tokens_entree = compter_tokens(prompt) + tokens_contexte
        tokens_sortie = max(8, min(sortie_max, m.sortie_max, int(tirage.lognormvariate(4.6, 0.7))))
        phrases = [f"[{m.nom}]"]
        while compter_tokens(" ".join(phrases)) < tokens_sortie:
            phrases.append(tirage.choice(PHRASES))
        latence = duree_simulee(m, tokens_sortie, tirage.random())
        if self.attendre:
            attente = latence / 1000 / self.acceleration
            time.sleep(attente)
            self.attente_cumulee += attente
        return ResultatFournisseur(" ".join(phrases), tokens_entree, tokens_sortie, latence)
