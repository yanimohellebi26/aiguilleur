"""Objets métier et vocabulaire commun aux deux bases."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import NamedTuple

from cassandra.util import datetime_from_uuid1, uuid_from_time

from . import argent

# Statut d'un appel consigné dans le journal
EN_COURS = "en_cours"        # intention écrite, issue pas encore connue
OK = "ok"                    # servi par un fournisseur
CACHE = "cache"              # servi par le cache de réponses
ERREUR = "erreur"            # tous les fournisseurs essayés ont échoué
INTERROMPU = "interrompu"    # la passerelle s'est arrêtée avant de consigner l'issue

# Motif de refus : un appel refusé n'atteint aucun fournisseur et n'est pas consigné
REFUS_CLE = "cle_inconnue"
REFUS_REVOQUEE = "cle_revoquee"
REFUS_MODELE = "modele_non_autorise"
REFUS_QUOTA = "quota_depasse"
REFUS_BUDGET = "budget_epuise"

TACHES = ("dialogue", "code", "resume", "extraction", "traduction", "raisonnement", "vision")


class Tarif(NamedTuple):
    """Reflet du type CQL `tarif` (les champs sont dans le même ordre)."""
    prix_entree: Decimal
    prix_sortie: Decimal
    devise: str = "EUR"


@dataclass
class Modele:
    modele_id: str
    fournisseur_id: str
    nom: str
    version: str
    statut: str
    taches: set[str]
    fenetre_contexte: int
    sortie_max: int
    qualite: int
    tarif: Tarif
    secours: list[str] = field(default_factory=list)
    ajoute_le: datetime | None = None

    @property
    def prix_mixte(self) -> Decimal:
        return argent.prix_mixte(self.tarif.prix_entree, self.tarif.prix_sortie)

    def cout(self, tokens_entree: int, tokens_sortie: int) -> Decimal:
        return argent.cout_appel(self.tarif.prix_entree, self.tarif.prix_sortie, tokens_entree, tokens_sortie)

    @classmethod
    def depuis_ligne(cls, ligne) -> "Modele":
        """Construit l'objet à partir d'une ligne de la table `modeles`."""
        return cls(
            modele_id=ligne.modele_id, fournisseur_id=ligne.fournisseur_id, nom=ligne.nom,
            version=ligne.version, statut=ligne.statut, taches=set(ligne.taches or ()),
            fenetre_contexte=ligne.fenetre_contexte, sortie_max=ligne.sortie_max, qualite=ligne.qualite,
            tarif=Tarif(ligne.tarif.prix_entree, ligne.tarif.prix_sortie, ligne.tarif.devise),
            secours=list(ligne.secours or ()), ajoute_le=ligne.ajoute_le,
        )

    @classmethod
    def depuis_fiche(cls, fiche: dict) -> "Modele":
        """Construit l'objet à partir du HASH Redis `…:modele:<id>` (toutes les valeurs y sont du texte)."""
        return cls(
            modele_id=fiche["modele_id"], fournisseur_id=fiche["fournisseur_id"], nom=fiche["nom"],
            version=fiche["version"], statut=fiche["statut"],
            taches=set(filter(None, fiche.get("taches", "").split(","))),
            fenetre_contexte=int(fiche["fenetre_contexte"]), sortie_max=int(fiche["sortie_max"]),
            qualite=int(fiche["qualite"]),
            tarif=Tarif(Decimal(fiche["prix_entree"]), Decimal(fiche["prix_sortie"]), fiche.get("devise", "EUR")),
            secours=list(filter(None, fiche.get("secours", "").split(","))),
        )

    def en_fiche(self) -> dict[str, str]:
        """Représentation à plat pour le HASH Redis. Les prix restent du texte : pas de flottant."""
        return {
            "modele_id": self.modele_id, "fournisseur_id": self.fournisseur_id, "nom": self.nom,
            "version": self.version, "statut": self.statut, "taches": ",".join(sorted(self.taches)),
            "fenetre_contexte": str(self.fenetre_contexte), "sortie_max": str(self.sortie_max),
            "qualite": str(self.qualite), "prix_entree": str(self.tarif.prix_entree),
            "prix_sortie": str(self.tarif.prix_sortie), "devise": self.tarif.devise,
            "prix_mixte": str(self.prix_mixte), "secours": ",".join(self.secours),
        }


@dataclass
class Appel:
    """Un appel tel qu'il est consigné dans le journal Cassandra."""
    appel_id: uuid.UUID                 # timeuuid : contient l'instant de l'appel
    app_id: str
    equipe_id: str
    statut: str
    tache: str = "dialogue"
    modele_demande: str | None = None
    modele_servi: str | None = None
    fournisseur_id: str | None = None
    tokens_entree: int = 0
    tokens_sortie: int = 0
    cout: Decimal = Decimal(0)
    cout_estime: Decimal = Decimal(0)
    latence_ms: int = 0
    empreinte_requete: str | None = None
    parametres: dict[str, str] = field(default_factory=dict)
    essais: list[str] = field(default_factory=list)
    erreur: str | None = None
    prompt: str | None = None
    reponse: str | None = None
    session_id: uuid.UUID | None = None
    etape: int | None = None
    acteur: str | None = None

    @property
    def instant(self) -> datetime:
        return instant_de(self.appel_id)

    @property
    def jour(self) -> date:
        return self.instant.date()

    @property
    def modele(self) -> str | None:
        """Le modèle auquel rattacher l'appel : celui qui a servi, sinon celui qui était demandé."""
        return self.modele_servi or self.modele_demande


@dataclass
class Demande:
    """Ce qu'une application envoie à la passerelle."""
    cle: str
    prompt: str
    modele: str | None = None          # sinon la passerelle choisit le moins cher pour la tâche
    tache: str = "dialogue"
    temperature: float = 0.0
    sortie_max: int = 256
    session_id: uuid.UUID | None = None
    acteur: str | None = None          # rôle de l'agent qui parle, dans une session à plusieurs agents
    tokens_contexte: int = 0           # tokens de contexte joints (documents, historique) : comptés, pas stockés
    # Partie 2
    messages: list[dict] | None = None # conversation au format OpenAI ; `prompt` en est la version texte
    tracer: bool = False               # consigner l'appel comme un span « llm » de la trace de la session
    span_parent: uuid.UUID | None = None   # span (étape d'agent) dont l'appel dépend


@dataclass
class Operation:
    """Une ligne de la trace d'un appel : quelle base, quelle opération, quel résultat."""
    base: str            # 'Redis' | 'Cassandra' | 'Fournisseur' | 'Passerelle'
    operation: str
    resultat: str
    duree_ms: float = 0.0


@dataclass
class Reponse:
    """Ce que la passerelle renvoie, avec la trace de tout ce qu'elle a fait."""
    verdict: str                        # 'servi' | 'cache' | 'refuse' | 'erreur'
    motif: str = ""
    appel_id: uuid.UUID | None = None
    modele_servi: str | None = None
    fournisseur_id: str | None = None
    texte: str = ""
    tokens_entree: int = 0
    tokens_sortie: int = 0
    cout: Decimal = Decimal(0)
    latence_ms: int = 0                 # durée chez le fournisseur (simulée)
    passerelle_ms: float = 0.0          # temps réellement passé dans la passerelle et les deux bases
    quota_restant: int | None = None
    budget_restant: Decimal | None = None
    tentatives_budget: int = 0          # tentatives de la réservation (WATCH / MULTI / EXEC)
    essais: list[str] = field(default_factory=list)
    trace: list[Operation] = field(default_factory=list)

    @property
    def accepte(self) -> bool:
        return self.verdict in ("servi", "cache")


def instant_de(identifiant: uuid.UUID) -> datetime:
    """L'instant contenu dans un timeuuid (UUID version 1), en UTC."""
    return datetime_from_uuid1(identifiant).replace(tzinfo=timezone.utc)


def nouvel_identifiant(instant: datetime | None = None) -> uuid.UUID:
    """Un timeuuid pour maintenant, ou pour un instant donné (jeu de données historique)."""
    return uuid_from_time(instant) if instant else uuid.uuid1()


def maintenant() -> datetime:
    return datetime.now(timezone.utc)


def jour_de(instant: datetime) -> date:
    return instant.astimezone(timezone.utc).date()


def mois_de(instant: datetime | date) -> str:
    if isinstance(instant, datetime):
        instant = instant.astimezone(timezone.utc)
    return f"{instant.year:04d}-{instant.month:02d}"
