"""Un agent de démonstration, pour produire des traces réalistes : le traitement d'un ticket de support.

Quatre rôles (orchestrateur, chercheur, rédacteur, relecteur), trois outils simulés, des appels de
modèle qui passent par la passerelle. L'outil de lecture du compte échoue parfois (délai dépassé) et
l'agent réessaie ; le contrôle qualité renvoie parfois la réponse à reprendre. Le tirage dépend de
la graine : une même graine rejoue la même exécution, au cache de réponses près.
"""

from __future__ import annotations

import random
import time
import uuid

from ..connexions import Contexte
from ..domaine import Demande
from ..services.passerelle import Passerelle
from ..services.traces import Traceur

APPLICATION = "agent-onboarding"
DELAI_LIRE_COMPTE = 200          # ms : au-delà, l'agent abandonne l'appel à l'outil et réessaie

TICKETS = [
    ("Je n'arrive plus à me connecter depuis le changement de mot de passe.", "compte"),
    ("Ma facture de novembre compte deux fois le même abonnement.", "facturation"),
    ("Comment inviter un collègue dans mon espace de travail ?", "utilisation"),
    ("L'export CSV s'arrête à 10 000 lignes, est-ce normal ?", "utilisation"),
    ("Je souhaite passer à l'offre annuelle en cours de mois.", "facturation"),
    ("Mon compte a été bloqué après trois essais, que faire ?", "compte"),
]
DOCUMENTS = {
    "compte": ["Réinitialiser son mot de passe", "Déblocage après plusieurs essais", "Double authentification"],
    "facturation": ["Lire sa facture", "Changer d'offre en cours de mois", "Demander un avoir"],
    "utilisation": ["Inviter un membre", "Limites de l'export", "Rôles et droits d'accès"],
}


class ErreurOutil(Exception):
    pass


def _attendre(tirage: random.Random, minimum: int, maximum: int) -> None:
    time.sleep(tirage.randint(minimum, maximum) / 1000)


def executer(ctx: Contexte, passerelle: Passerelle, cle: str, app_id: str = APPLICATION,
             graine: int | None = None) -> uuid.UUID:
    """Traite un ticket de bout en bout et renvoie l'identifiant de la session (= de la trace)."""
    tirage = random.Random(graine)
    question, theme = tirage.choice(TICKETS)
    numero = tirage.randint(1000, 9999)
    session_id = passerelle.ouvrir_session(cle, objet=f"Ticket {numero} ({theme})")
    traceur = Traceur(ctx, session_id, app_id)

    with traceur.span("agent", "agent-support", acteur="orchestrateur", entree=question, ticket=str(numero)):
        with traceur.etape("comprendre la demande", acteur="orchestrateur"):
            traceur.appeler(passerelle, Demande(cle, f"Classe ce ticket (compte, facturation, utilisation) : {question}",
                                                modele="ceres-flash", tache="extraction", sortie_max=32, temperature=0.0))

        with traceur.etape("chercher dans la documentation", acteur="chercheur"):
            with traceur.outil("recherche_documentaire", entree=question) as s:
                _attendre(tirage, 30, 90)
                trouves = tirage.sample(DOCUMENTS[theme], k=tirage.randint(1, 3))
                s.sortie, s.attributs["documents"] = " | ".join(trouves), str(len(trouves))
            traceur.appeler(passerelle, Demande(cle, f"Résume ces articles pour répondre au ticket : {' ; '.join(trouves)}",
                                                tache="resume", sortie_max=200, temperature=0.0))

        with traceur.etape("consulter le compte", acteur="chercheur"):
            for essai in range(1, 4):
                try:
                    with traceur.outil("lire_compte", entree=f"compte du ticket {numero}", essai=str(essai)) as s:
                        if tirage.random() < 0.35:
                            time.sleep(DELAI_LIRE_COMPTE / 1000)          # l'outil ne répond pas : on abandonne au délai
                            raise ErreurOutil(f"délai dépassé ({DELAI_LIRE_COMPTE} ms)")
                        _attendre(tirage, 15, 45)
                        s.sortie = f"offre {'annuelle' if tirage.random() < 0.3 else 'mensuelle'}, compte actif"
                    break
                except ErreurOutil:
                    continue

        with traceur.etape("rédiger la réponse", acteur="redacteur"):
            brouillon = traceur.appeler(passerelle, Demande(cle, f"Rédige une réponse courte et polie au ticket : {question}",
                                                            modele="aquilon-moyen", sortie_max=300, temperature=0.7))

        with traceur.etape("contrôler la réponse", acteur="relecteur"):
            with traceur.outil("controle_qualite", entree=(brouillon.texte or "")[:200]) as s:
                _attendre(tirage, 10, 30)
                a_reprendre = tirage.random() < 0.4
                s.sortie = "à reprendre : ton trop technique" if a_reprendre else "conforme"
            if a_reprendre:
                traceur.appeler(passerelle, Demande(cle, f"Reformule plus simplement : {(brouillon.texte or '')[:300]}",
                                                    modele="aquilon-moyen", sortie_max=250, temperature=0.7,
                                                    acteur="redacteur"))
    return session_id
