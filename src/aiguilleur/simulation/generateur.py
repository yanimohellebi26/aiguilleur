"""Générateur du jeu de données : un mois de trafic d'une passerelle LLM d'entreprise.

Tout est fictif et tout est déterministe : la même taille, la même graine et la même date de
référence produisent exactement les mêmes fichiers (le manifeste en garde les empreintes).

Le trafic a les traits d'un trafic réel :
  - quelques applications font l'essentiel des appels ; le volume baisse la nuit et le week-end,
    sauf pour les traitements par lots, qui tournent la nuit ;
  - longueurs, durées et coûts sont dispersés et liés : une longue réponse dure et coûte plus ;
  - une part des requêtes se répète (le cache a de quoi servir) ;
  - les agents travaillent par sessions de plusieurs étapes ;
  - un taux d'erreur faible et permanent, plus un incident de trois heures chez un fournisseur ;
  - une journée de dépense inhabituelle (campagne d'essais).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import random
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from cassandra.util import uuid_from_time

from ..config import RACINE
from ..domaine import CACHE, ERREUR, OK, Modele, Tarif
from ..empreintes import compter_tokens, empreinte_cle
from .fournisseurs import duree_simulee

DATE_DE_REFERENCE = date(2026, 12, 12)     # dernier jour du jeu de données
HEURE_DE_FIN = 12                          # le dernier jour s'arrête à midi (UTC) : la suite est « en direct »
DUREE_DU_CACHE = 3600                      # durée de validité simulée d'une réponse en cache
NOEUD = 0x0C7201000001                     # nœud fixe des timeuuid : identifiants reproductibles

TAILLES = {
    "petit": {"jours": 4, "facteur": 0.25},
    "moyen": {"jours": 30, "facteur": 1.0},
    "grand": {"jours": 60, "facteur": 2.5},
}

FOURNISSEURS = [
    {"fournisseur_id": "aquilon", "nom": "Aquilon IA", "region": "eu-ouest", "statut": "actif", "site": "https://aquilon.example"},
    {"fournisseur_id": "boree", "nom": "Borée Labs", "region": "eu-nord", "statut": "actif", "site": "https://boree.example"},
    {"fournisseur_id": "ceres", "nom": "Cérès Compute", "region": "us-est", "statut": "actif", "site": "https://ceres.example"},
    {"fournisseur_id": "dedale", "nom": "Dédale Research", "region": "us-ouest", "statut": "actif", "site": "https://dedale.example"},
    {"fournisseur_id": "eole", "nom": "Éole Modèles ouverts", "region": "eu-ouest", "statut": "actif", "site": "https://eole.example"},
    {"fournisseur_id": "fortuna", "nom": "Fortuna Cloud", "region": "asie-est", "statut": "actif", "site": "https://fortuna.example"},
]
TAUX_D_ERREUR = {"aquilon": 0.008, "boree": 0.012, "ceres": 0.010, "dedale": 0.006, "eole": 0.020, "fortuna": 0.015}

# identifiant, fournisseur, nom, version, tâches, contexte, sortie max, qualité, prix entrée, prix sortie, secours, statut
MODELES = [
    ("aquilon-grand", "aquilon", "Aquilon Grand", "2026-09", "dialogue code raisonnement vision resume", 200_000, 8192, 92, "2.50", "10.00", ["boree-ultra", "dedale-pro"], "actif"),
    ("aquilon-moyen", "aquilon", "Aquilon Moyen", "2026-09", "dialogue code resume extraction traduction", 128_000, 4096, 81, "0.40", "1.60", ["ceres-flash", "eole-70"], "actif"),
    ("aquilon-petit", "aquilon", "Aquilon Petit", "2026-06", "dialogue resume extraction traduction", 32_000, 2048, 64, "0.10", "0.40", ["eole-8", "ceres-nano"], "actif"),
    ("aquilon-vision", "aquilon", "Aquilon Vision", "2026-03", "vision extraction", 64_000, 2048, 78, "1.20", "3.60", ["dedale-vision"], "actif"),
    ("boree-ultra", "boree", "Borée Ultra", "2026-10", "dialogue code raisonnement resume", 256_000, 8192, 95, "3.00", "15.00", ["aquilon-grand", "dedale-pro"], "actif"),
    ("boree-code", "boree", "Borée Code", "2026-08", "code", 128_000, 8192, 86, "0.90", "2.70", ["fortuna-code", "aquilon-moyen"], "actif"),
    ("boree-rapide", "boree", "Borée Rapide", "2026-05", "dialogue resume traduction extraction", 64_000, 4096, 70, "0.20", "0.80", ["aquilon-petit", "eole-8"], "actif"),
    ("boree-penseur", "boree", "Borée Penseur", "2026-11", "raisonnement code", 128_000, 16_384, 97, "5.00", "20.00", ["boree-ultra"], "actif"),
    ("ceres-flash", "ceres", "Cérès Flash", "2026-07", "dialogue code resume extraction traduction", 128_000, 4096, 79, "0.30", "1.20", ["aquilon-moyen"], "actif"),
    ("ceres-nano", "ceres", "Cérès Nano", "2026-04", "dialogue extraction traduction", 16_000, 1024, 55, "0.05", "0.20", ["aquilon-petit", "eole-8"], "actif"),
    ("ceres-pro", "ceres", "Cérès Pro", "2026-10", "dialogue code raisonnement vision resume", 200_000, 8192, 90, "2.00", "8.00", ["aquilon-grand"], "actif"),
    ("ceres-vision", "ceres", "Cérès Vision", "2026-06", "vision extraction resume", 128_000, 4096, 83, "1.00", "4.00", ["aquilon-vision"], "actif"),
    ("dedale-pro", "dedale", "Dédale Pro", "2026-09", "dialogue code raisonnement resume traduction", 400_000, 16_384, 94, "2.80", "11.00", ["boree-ultra", "aquilon-grand"], "actif"),
    ("dedale-vision", "dedale", "Dédale Vision", "2026-05", "vision extraction", 100_000, 4096, 85, "1.50", "4.50", ["ceres-vision"], "actif"),
    ("dedale-mini", "dedale", "Dédale Mini", "2026-02", "dialogue resume extraction traduction", 64_000, 2048, 68, "0.15", "0.60", ["boree-rapide"], "actif"),
    ("dedale-labo", "dedale", "Dédale Labo", "préversion", "raisonnement", 64_000, 4096, 89, "4.00", "12.00", [], "inactif"),
    ("eole-8", "eole", "Éole 8", "2026-01", "dialogue resume traduction", 8000, 1024, 50, "0.04", "0.08", ["ceres-nano"], "actif"),
    ("eole-70", "eole", "Éole 70", "2026-04", "dialogue code resume extraction traduction", 128_000, 4096, 76, "0.35", "0.70", ["ceres-flash"], "actif"),
    ("eole-code", "eole", "Éole Code", "2026-03", "code", 32_000, 4096, 72, "0.25", "0.50", ["boree-code"], "actif"),
    ("eole-traduction", "eole", "Éole Traduction", "2026-02", "traduction", 16_000, 2048, 74, "0.12", "0.24", ["boree-rapide"], "actif"),
    ("fortuna-code", "fortuna", "Fortuna Code", "2026-08", "code raisonnement", 160_000, 8192, 88, "1.10", "4.40", ["boree-code"], "actif"),
    ("fortuna-lite", "fortuna", "Fortuna Lite", "2026-05", "dialogue resume extraction", 32_000, 2048, 60, "0.07", "0.28", ["ceres-nano", "eole-8"], "actif"),
    ("fortuna-max", "fortuna", "Fortuna Max", "2026-10", "dialogue code raisonnement resume vision", 1_000_000, 8192, 91, "2.20", "9.00", ["ceres-pro"], "actif"),
    ("fortuna-ancien", "fortuna", "Fortuna Ancien", "2025-03", "dialogue resume", 16_000, 1024, 45, "0.50", "1.50", [], "inactif"),
]

EQUIPES = [
    {"equipe_id": "support", "nom": "Support client", "responsable": "Inès Faure", "budget_mensuel": "8.00"},
    {"equipe_id": "recherche", "nom": "Recherche", "responsable": "Malo Kerbrat", "budget_mensuel": "120.00"},
    {"equipe_id": "donnees", "nom": "Données", "responsable": "Sofia Lambert", "budget_mensuel": "35.00"},
    {"equipe_id": "produit", "nom": "Produit", "responsable": "Théo Marchal", "budget_mensuel": "5.00"},
    {"equipe_id": "juridique", "nom": "Juridique", "responsable": "Clara Besson", "budget_mensuel": "45.00"},
]

# Une application : volume quotidien, modèles autorisés (le premier est le plus utilisé), température,
# part de requêtes fréquentes, contexte joint (tokens), sortie maximale, sessions (étapes min, max).
APPLICATIONS = [
    {"app_id": "assistant-support", "equipe_id": "support", "nom": "Assistant du support", "type": "assistant", "quota": 120, "tache": "dialogue", "modeles": ["aquilon-moyen", "ceres-flash", "aquilon-petit"], "par_jour": 260, "temperature": 0.0, "frequentes": 0.55, "contexte": (600, 2500), "sortie_max": 512, "etiquettes": ["production", "client"]},
    {"app_id": "tri-tickets", "equipe_id": "support", "nom": "Tri des tickets", "type": "lot", "quota": 300, "tache": "extraction", "modeles": ["ceres-nano", "aquilon-petit", "eole-8"], "par_jour": 180, "temperature": 0.0, "frequentes": 0.10, "contexte": (200, 900), "sortie_max": 128, "etiquettes": ["production"]},
    {"app_id": "resume-appels", "equipe_id": "support", "nom": "Résumé des appels", "type": "lot", "quota": 120, "tache": "resume", "modeles": ["boree-rapide", "dedale-mini"], "par_jour": 60, "temperature": 0.2, "frequentes": 0.0, "contexte": (3000, 9000), "sortie_max": 600, "etiquettes": ["production"]},
    {"app_id": "hemicycle", "equipe_id": "recherche", "nom": "Hémicycle (débat multi-agents)", "type": "agent", "quota": 240, "tache": "raisonnement", "modeles": ["aquilon-grand", "boree-ultra", "dedale-pro", "ceres-pro"], "par_jour": 108, "temperature": 0.7, "frequentes": 0.0, "contexte": (1500, 3000), "sortie_max": 900, "sessions": (36, 36), "etiquettes": ["recherche", "agents"]},
    {"app_id": "veille-scientifique", "equipe_id": "recherche", "nom": "Veille scientifique", "type": "rag", "quota": 90, "tache": "resume", "modeles": ["ceres-flash", "eole-70", "aquilon-moyen"], "par_jour": 70, "temperature": 0.0, "frequentes": 0.25, "contexte": (6000, 20_000), "sortie_max": 800, "etiquettes": ["recherche"]},
    {"app_id": "banc-essai", "equipe_id": "recherche", "nom": "Banc d'essai des modèles", "type": "lot", "quota": 600, "tache": "raisonnement", "modeles": ["boree-penseur", "boree-ultra", "dedale-pro", "fortuna-max"], "par_jour": 25, "temperature": 0.0, "frequentes": 0.0, "contexte": (2000, 6000), "sortie_max": 2500, "etiquettes": ["recherche", "evaluation"]},
    {"app_id": "extracteur-factures", "equipe_id": "donnees", "nom": "Extraction de factures", "type": "lot", "quota": 300, "tache": "vision", "modeles": ["ceres-vision", "aquilon-vision", "dedale-vision"], "par_jour": 120, "temperature": 0.0, "frequentes": 0.05, "contexte": (1500, 4500), "sortie_max": 500, "etiquettes": ["production"]},
    {"app_id": "sql-copilote", "equipe_id": "donnees", "nom": "Copilote SQL", "type": "assistant", "quota": 90, "tache": "code", "modeles": ["boree-code", "fortuna-code", "eole-code"], "par_jour": 150, "temperature": 0.0, "frequentes": 0.30, "contexte": (800, 5000), "sortie_max": 700, "etiquettes": ["interne"]},
    {"app_id": "qualite-donnees", "equipe_id": "donnees", "nom": "Agent qualité des données", "type": "agent", "quota": 120, "tache": "extraction", "modeles": ["eole-70", "ceres-flash"], "par_jour": 40, "temperature": 0.3, "frequentes": 0.0, "contexte": (1000, 4000), "sortie_max": 400, "sessions": (4, 12), "etiquettes": ["interne", "agents"]},
    {"app_id": "copilote-redaction", "equipe_id": "produit", "nom": "Copilote de rédaction", "type": "assistant", "quota": 60, "tache": "dialogue", "modeles": ["aquilon-moyen", "boree-rapide"], "par_jour": 110, "temperature": 0.7, "frequentes": 0.0, "contexte": (300, 2000), "sortie_max": 700, "etiquettes": ["production"]},
    {"app_id": "traducteur", "equipe_id": "produit", "nom": "Traduction de l'interface", "type": "lot", "quota": 300, "tache": "traduction", "modeles": ["eole-traduction", "boree-rapide", "aquilon-petit"], "par_jour": 90, "temperature": 0.0, "frequentes": 0.45, "contexte": (0, 300), "sortie_max": 300, "etiquettes": ["production"]},
    {"app_id": "agent-onboarding", "equipe_id": "produit", "nom": "Agent d'accueil", "type": "agent", "quota": 60, "tache": "dialogue", "modeles": ["ceres-flash", "aquilon-moyen"], "par_jour": 45, "temperature": 0.5, "frequentes": 0.0, "contexte": (500, 2500), "sortie_max": 400, "sessions": (3, 9), "etiquettes": ["production", "agents"]},
    {"app_id": "prototype-vocal", "equipe_id": "produit", "nom": "Prototype vocal", "type": "assistant", "quota": 30, "tache": "dialogue", "modeles": ["aquilon-petit"], "par_jour": 15, "temperature": 0.7, "frequentes": 0.0, "contexte": (100, 600), "sortie_max": 200, "etiquettes": ["prototype"]},
    {"app_id": "analyse-contrats", "equipe_id": "juridique", "nom": "Analyse de contrats", "type": "rag", "quota": 60, "tache": "raisonnement", "modeles": ["dedale-pro", "aquilon-grand"], "par_jour": 35, "temperature": 0.0, "frequentes": 0.10, "contexte": (15_000, 60_000), "sortie_max": 1200, "etiquettes": ["production", "confidentiel"]},
    {"app_id": "agent-conformite", "equipe_id": "juridique", "nom": "Agent de conformité", "type": "agent", "quota": 60, "tache": "raisonnement", "modeles": ["ceres-pro", "dedale-pro"], "par_jour": 30, "temperature": 0.2, "frequentes": 0.0, "contexte": (4000, 12_000), "sortie_max": 800, "sessions": (4, 10), "etiquettes": ["production", "agents"]},
    {"app_id": "resume-jurisprudence", "equipe_id": "juridique", "nom": "Résumé de jurisprudence", "type": "lot", "quota": 120, "tache": "resume", "modeles": ["dedale-mini", "aquilon-moyen"], "par_jour": 25, "temperature": 0.0, "frequentes": 0.15, "contexte": (8000, 25_000), "sortie_max": 900, "etiquettes": ["production"]},
]
CLES_SECONDAIRES = ("assistant-support", "hemicycle", "sql-copilote", "analyse-contrats")
CLES_REVOQUEES = ("tri-tickets", "copilote-redaction")

HEURES_DE_JOUR = [1, 1, 1, 1, 1, 2, 4, 8, 14, 18, 19, 17, 12, 14, 18, 18, 15, 11, 7, 5, 4, 3, 2, 1]
HEURES_DE_NUIT = [6, 14, 18, 16, 10, 4, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 3, 4]
WEEK_END = {"assistant": 0.30, "agent": 0.50, "rag": 0.40, "lot": 1.00}
SORTIE = {"dialogue": 5.0, "code": 5.5, "resume": 5.6, "extraction": 4.2, "traduction": 4.6, "raisonnement": 6.2, "vision": 5.0}

GABARITS = {
    "dialogue": ["Comment faire pour {x} ?", "Un client demande comment {x} : que lui répondre ?", "Quelle est la procédure pour {x} ?", "Rédige une réponse courtoise au sujet de : {x}."],
    "code": ["Écris une requête SQL qui calcule {x}.", "Explique cette erreur et corrige-la : {x}.", "Propose un test unitaire pour {x}.", "Optimise la requête qui sert à {x}."],
    "resume": ["Résume en cinq points le document « {x} ».", "Donne les décisions et les actions du compte rendu « {x} ».", "Synthétise les apports de « {x} » pour un lecteur pressé."],
    "extraction": ["Extrais le demandeur, l'urgence et la catégorie du ticket « {x} ».", "Relève les champs incohérents dans le lot « {x} ».", "Classe le message « {x} » parmi les catégories connues."],
    "traduction": ["Traduis en anglais : « {x} ».", "Traduis en espagnol : « {x} ».", "Traduis en allemand : « {x} »."],
    "raisonnement": ["Compare les options pour {x} et justifie un choix.", "Quels sont les risques liés à {x} ? Classe-les.", "Analyse la clause relative à {x} et signale les points d'attention."],
    "vision": ["Décris le document scanné {x} et relève le montant, la date et l'émetteur.", "Lis la facture {x} et renvoie ses lignes au format JSON."],
}
SUJETS = {
    "dialogue": ["réinitialiser son mot de passe", "modifier son moyen de paiement", "exporter ses données", "résilier son abonnement", "ajouter un utilisateur", "obtenir une facture", "changer d'offre", "activer la double authentification", "signaler une panne", "suivre une livraison", "demander un remboursement", "mettre à jour son adresse"],
    "code": ["le chiffre d'affaires par mois", "le taux de rétention à 30 jours", "KeyError: 'client_id'", "la déduplication des commandes", "les dix clients les plus actifs", "TypeError: unsupported operand", "le panier moyen par région", "la jointure commandes-clients"],
    "resume": ["Comité produit de novembre", "Étude de marché Europe", "Rapport d'incident du 3 décembre", "Arrêt de la cour d'appel n° 2214", "Article sur les modèles de diffusion", "Bilan trimestriel du support", "Note de cadrage du projet Atlas"],
    "extraction": ["Impossible de me connecter depuis ce matin", "Double prélèvement sur ma carte", "Demande de devis pour 50 licences", "Lot clients_2026_11", "Lot commandes_2026_12", "Le bouton Exporter ne répond plus"],
    "traduction": ["Enregistrer les modifications", "Votre session a expiré", "Aucun résultat pour cette recherche", "Bienvenue dans votre espace", "Une erreur est survenue, réessayez", "Paramètres du compte", "Supprimer définitivement ?"],
    "raisonnement": ["la limitation de responsabilité", "le transfert de données hors UE", "la résiliation anticipée", "la propriété intellectuelle des livrables", "la clause de non-concurrence", "le choix d'un hébergeur", "la durée de conservation des journaux"],
    "vision": ["FAC-2026-1187", "FAC-2026-1203", "FAC-2026-1240", "BL-88213", "FAC-2026-1291", "NDF-0457"],
}
DEBATS = ["Faut-il plafonner le prix de l'électricité ?", "Faut-il généraliser la semaine de quatre jours ?", "Faut-il taxer les robots ?", "Faut-il interdire les voitures en centre-ville ?", "Faut-il un revenu universel ?", "Faut-il ouvrir les données de santé à la recherche ?"]
ACTEURS = ("planificateur", "executant", "verificateur")


def cle_de_demonstration(app_id: str, libelle: str = "principale", graine: int = 42) -> str:
    """Clé d'API fictive d'une application du jeu de données, recalculable à partir de la graine.

    Ce n'est pas un secret : elle ne donne accès qu'aux fournisseurs simulés de ce projet.
    """
    secret = hashlib.sha256(f"{graine}|{app_id}|{libelle}".encode()).hexdigest()[:16]
    return f"oct_{app_id}_{secret}"


def _json(valeur):
    return str(valeur) if isinstance(valeur, Decimal) else valeur


def modeles_du_catalogue(ajoute_le: datetime) -> list[Modele]:
    return [Modele(i, f, nom, version, statut, set(taches.split()), contexte, sortie, qualite,
                   Tarif(Decimal(pe), Decimal(ps)), list(secours), ajoute_le)
            for (i, f, nom, version, taches, contexte, sortie, qualite, pe, ps, secours, statut) in MODELES]


def _poisson(tirage: random.Random, moyenne: float) -> int:
    if moyenne <= 0:
        return 0
    if moyenne > 40:                                   # approximation normale pour les grandes moyennes
        return max(0, int(round(tirage.gauss(moyenne, math.sqrt(moyenne)))))
    limite, produit, n = math.exp(-moyenne), 1.0, 0
    while True:
        produit *= tirage.random()
        if produit <= limite:
            return n
        n += 1


def _instant(tirage: random.Random, jour: date, heures: list[int]) -> datetime:
    heure = tirage.choices(range(24), weights=heures)[0]
    return datetime.combine(jour, time(heure, tirage.randrange(60), tirage.randrange(60), tirage.randrange(1_000_000)),
                            tzinfo=timezone.utc)


def _identifiant(tirage: random.Random, instant: datetime):
    return uuid_from_time(instant, node=NOEUD, clock_seq=tirage.getrandbits(14))


class Generateur:
    def __init__(self, taille: str = "moyen", graine: int = 42, fin: date = DATE_DE_REFERENCE):
        self.taille, self.graine, self.fin = taille, graine, fin
        self.jours = [fin - timedelta(days=i) for i in range(TAILLES[taille]["jours"] - 1, -1, -1)]
        self.facteur = TAILLES[taille]["facteur"]
        self.tirage = random.Random(f"aiguilleur|{taille}|{graine}|{fin.isoformat()}")
        self.modeles = {m.modele_id: m for m in modeles_du_catalogue(
            datetime.combine(self.jours[0] - timedelta(days=60), time(9), tzinfo=timezone.utc))}
        self.incident = (fin - timedelta(days=min(9, len(self.jours) - 2)), "ceres", 13, 16)   # jour, fournisseur, de, à
        self.campagne = fin - timedelta(days=min(4, len(self.jours) - 1))                      # journée de dépense inhabituelle
        self.vu_en_cache: dict[tuple, tuple[datetime, int]] = {}
        self.appels: list[dict] = []
        self.sessions: list[dict] = []

    # --- requêtes ------------------------------------------------------------------------------

    def prompt_pour(self, application: dict) -> tuple[str, int]:
        """Un prompt et la taille de son contexte. Les requêtes fréquentes reviennent à l'identique."""
        t, tache = self.tirage, application["tache"]
        bas, haut = application["contexte"]
        if t.random() < application["frequentes"]:
            gabarit, sujet = GABARITS[tache][0], t.choice(SUJETS[tache][:6])
            prompt = gabarit.format(x=sujet)
            contexte = bas + int(hashlib.sha256(prompt.encode()).hexdigest(), 16) % max(1, (haut - bas) // 4)
            return prompt, contexte
        prompt = t.choice(GABARITS[tache]).format(x=t.choice(SUJETS[tache]))
        return f"{prompt} (réf. {t.randrange(100_000, 999_999)})", t.randint(bas, haut)

    def _taux_d_erreur(self, fournisseur_id: str, instant: datetime) -> float:
        jour, fournisseur, debut, fin = self.incident
        if instant.date() == jour and fournisseur_id == fournisseur and debut <= instant.hour < fin:
            return 0.75
        return TAUX_D_ERREUR[fournisseur_id]

    def _appel(self, application: dict, instant: datetime, prompt: str, contexte: int,
               session_id=None, etape=None, acteur=None) -> dict:
        t = self.tirage
        demande = self.modeles[t.choices(application["modeles"], weights=[0.62, 0.25, 0.09, 0.04][:len(application["modeles"])])[0]]
        tokens_entree = compter_tokens(prompt) + contexte
        ligne = {
            "appel_id": str(_identifiant(t, instant)), "instant": instant.isoformat(), "app_id": application["app_id"],
            "equipe_id": application["equipe_id"], "session_id": str(session_id) if session_id else "",
            "etape": etape or "", "acteur": acteur or "", "tache": application["tache"],
            "modele_demande": demande.modele_id, "modele_servi": "", "fournisseur_id": "", "statut": OK,
            "tokens_entree": tokens_entree, "tokens_sortie": 0, "cout": "0", "latence_ms": 0,
            "temperature": application["temperature"], "sortie_max": application["sortie_max"],
            "tokens_contexte": contexte, "essais": "", "erreur": "", "prompt": prompt,
        }
        # Cache : la même requête, sur le même modèle, déjà servie depuis moins d'une heure
        cle_de_cache = (demande.modele_id, prompt, contexte)
        if application["temperature"] == 0:
            precedent = self.vu_en_cache.get(cle_de_cache)
            if precedent and (instant - precedent[0]).total_seconds() < DUREE_DU_CACHE:
                ligne.update(statut=CACHE, modele_servi=demande.modele_id, fournisseur_id=demande.fournisseur_id,
                             tokens_sortie=precedent[1], essais="")
                return ligne
        # Fournisseur, puis modèles de secours autorisés pour l'application
        essais = []
        for candidat in [demande] + [self.modeles[s] for s in demande.secours if s in application["modeles"]]:
            if t.random() < self._taux_d_erreur(candidat.fournisseur_id, instant):
                essais.append(f"{candidat.modele_id}:echec")
                continue
            essais.append(candidat.modele_id)
            sortie = int(min(application["sortie_max"], candidat.sortie_max,
                             max(8, t.lognormvariate(SORTIE[application["tache"]], 0.6))))
            ligne.update(modele_servi=candidat.modele_id, fournisseur_id=candidat.fournisseur_id, tokens_sortie=sortie,
                         cout=str(candidat.cout(tokens_entree, sortie)),
                         latence_ms=duree_simulee(candidat, sortie, t.random()), essais="|".join(essais))
            if application["temperature"] == 0 and candidat is demande:
                self.vu_en_cache[cle_de_cache] = (instant, sortie)
            return ligne
        ligne.update(statut=ERREUR, essais="|".join(essais),
                     erreur="aucun fournisseur disponible (" + ", ".join(essais) + ")")
        return ligne

    # --- trafic --------------------------------------------------------------------------------

    def _volume(self, application: dict, jour: date) -> float:
        volume = application["par_jour"] * self.facteur
        if jour.weekday() >= 5:
            volume *= WEEK_END[application["type"]]
        if application["app_id"] == "banc-essai" and jour == self.campagne:
            volume *= 8
        return volume

    def _journee(self, application: dict, jour: date) -> None:
        t = self.tirage
        heures = HEURES_DE_NUIT if application["type"] == "lot" else HEURES_DE_JOUR
        limite = datetime.combine(self.fin, time(HEURE_DE_FIN), tzinfo=timezone.utc)
        if "sessions" not in application:
            for _ in range(_poisson(t, self._volume(application, jour))):
                instant = _instant(t, jour, heures)
                if instant < limite:
                    self.appels.append(self._appel(application, instant, *self.prompt_pour(application)))
            return
        mini, maxi = application["sessions"]
        for _ in range(_poisson(t, self._volume(application, jour) / ((mini + maxi) / 2))):
            instant = _instant(t, jour, heures)
            if instant >= limite:
                continue
            session_id = _identifiant(t, instant)
            hemicycle = application["app_id"] == "hemicycle"
            objet = f"Débat : {t.choice(DEBATS)}" if hemicycle else f"{application['nom']} — dossier {t.randrange(1000, 9999)}"
            self.sessions.append({"session_id": str(session_id), "app_id": application["app_id"], "objet": objet,
                                  "debut": instant.isoformat()})
            bas, haut = application["contexte"]
            for etape in range(1, t.randint(mini, maxi) + 1):
                if hemicycle:                              # 12 commissaires, 3 tours : 36 prises de parole
                    acteur, tour = f"commissaire-{(etape - 1) % 12 + 1:02d}", (etape - 1) // 12 + 1
                    prompt = f"Tour {tour} — {acteur}, donne ta position sur : {objet[8:]}"
                else:
                    acteur = ACTEURS[(etape - 1) % len(ACTEURS)]
                    prompt = f"Étape {etape} — {acteur} : " + t.choice(GABARITS[application["tache"]]).format(
                        x=t.choice(SUJETS[application["tache"]]))
                contexte = min(haut * 3, bas + 220 * etape + t.randint(0, 400))       # le contexte grossit avec la session
                ligne = self._appel(application, instant, prompt, contexte, session_id, etape, acteur)
                self.appels.append(ligne)
                instant += timedelta(milliseconds=int(ligne["latence_ms"]) + t.randint(1500, 8000))
                if instant >= limite:
                    break

    def generer(self) -> "Generateur":
        for jour in self.jours:
            for application in APPLICATIONS:
                self._journee(application, jour)
        self.appels.sort(key=lambda a: (a["instant"], a["appel_id"]))
        return self

    # --- comptes -------------------------------------------------------------------------------

    def cles(self) -> list[dict]:
        """Clés d'API fictives, dérivées de la graine. La clé en clair ne sert qu'aux démonstrations."""
        cles, creation = [], datetime.combine(self.jours[0] - timedelta(days=30), time(10), tzinfo=timezone.utc)
        for application in APPLICATIONS:
            libelles = ["principale"] + (["secondaire"] if application["app_id"] in CLES_SECONDAIRES else []) \
                + (["ancienne"] if application["app_id"] in CLES_REVOQUEES else [])
            for libelle in libelles:
                cle = cle_de_demonstration(application["app_id"], libelle, self.graine)
                cles.append({"cle": cle, "empreinte": empreinte_cle(cle), "app_id": application["app_id"],
                             "equipe_id": application["equipe_id"], "libelle": libelle,
                             "statut": "revoquee" if libelle == "ancienne" else "active",
                             "creee_le": creation.isoformat(),
                             "revoquee_le": (creation + timedelta(days=20)).isoformat() if libelle == "ancienne" else ""})
        return cles

    # --- fichiers ------------------------------------------------------------------------------

    def ecrire(self, dossier: Path | None = None) -> dict:
        dossier = dossier or RACINE / "data" / self.taille
        dossier.mkdir(parents=True, exist_ok=True)
        creation = datetime.combine(self.jours[0] - timedelta(days=45), time(9), tzinfo=timezone.utc).isoformat()
        contenus = {
            "fournisseurs.json": FOURNISSEURS,
            "modeles.json": [{**m.en_fiche(), "ajoute_le": m.ajoute_le.isoformat()} for m in self.modeles.values()],
            "equipes.json": [{**e, "creee_le": creation} for e in EQUIPES],
            "applications.json": [{"app_id": a["app_id"], "equipe_id": a["equipe_id"], "nom": a["nom"], "type": a["type"],
                                   "quota_par_minute": a["quota"], "modeles_autorises": a["modeles"],
                                   "preferences": {"tache": a["tache"], "cache": "oui" if a["temperature"] == 0 else "non",
                                                   "sortie_max": str(a["sortie_max"])},
                                   "etiquettes": a["etiquettes"], "creee_le": creation} for a in APPLICATIONS],
            "cles.json": self.cles(),
        }
        for nom, contenu in contenus.items():
            (dossier / nom).write_text(json.dumps(contenu, ensure_ascii=False, indent=1, default=_json) + "\n", encoding="utf-8")
        for nom, lignes in (("appels.csv", self.appels), ("sessions.csv", self.sessions)):
            with (dossier / nom).open("w", encoding="utf-8", newline="") as f:
                ecrivain = csv.DictWriter(f, fieldnames=list(lignes[0].keys()) if lignes else ["vide"])
                ecrivain.writeheader()
                ecrivain.writerows(lignes)
        manifeste = {
            "taille": self.taille, "graine": self.graine, "premier_jour": self.jours[0].isoformat(),
            "dernier_jour": self.fin.isoformat(), "fin": f"{self.fin.isoformat()}T{HEURE_DE_FIN:02d}:00:00+00:00",
            "incident": {"jour": self.incident[0].isoformat(), "fournisseur": self.incident[1],
                         "de": self.incident[2], "a": self.incident[3]},
            "campagne": self.campagne.isoformat(),
            "volumes": {"fournisseurs": len(FOURNISSEURS), "modeles": len(MODELES), "equipes": len(EQUIPES),
                        "applications": len(APPLICATIONS), "cles": len(contenus["cles.json"]),
                        "sessions": len(self.sessions), "appels": len(self.appels)},
            "empreintes": {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
                           for f in sorted(dossier.iterdir()) if f.name != "MANIFESTE.json"},
        }
        (dossier / "MANIFESTE.json").write_text(json.dumps(manifeste, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return manifeste

    def bilan(self) -> dict:
        """Quelques chiffres sur le trafic généré, pour vérifier qu'il est plausible."""
        par_statut, par_equipe, par_mois = {}, {}, {}
        for a in self.appels:
            par_statut[a["statut"]] = par_statut.get(a["statut"], 0) + 1
            par_equipe[a["equipe_id"]] = par_equipe.get(a["equipe_id"], Decimal(0)) + Decimal(a["cout"])
            cle = (a["equipe_id"], a["instant"][:7])
            par_mois[cle] = par_mois.get(cle, Decimal(0)) + Decimal(a["cout"])
        return {"appels": len(self.appels), "sessions": len(self.sessions), "par_statut": par_statut,
                "cout_par_equipe": {e: round(c, 2) for e, c in sorted(par_equipe.items())},
                "cout_par_equipe_et_mois": {f"{e} {m}": round(c, 2) for (e, m), c in sorted(par_mois.items())}}
