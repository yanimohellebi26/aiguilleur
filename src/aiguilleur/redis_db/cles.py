"""Nommage des clés Redis.

Toutes les clés du projet sont construites ici et nulle part ailleurs. Forme générale :

    <préfixe>:<famille>:<identifiant>[:<précision>]

Le préfixe isole le projet dans l'instance ; la famille dit le rôle de la clé ; l'identifiant fixe
la granularité (un modèle, une clé d'API et sa fenêtre, une équipe et son mois, une session…).

    Clé                                              Type     Durée de vie      Rôle
    …:modele:<id>                                    HASH     aucune            fiche d'un modèle
    …:idx:modeles:tache:<tâche>                      SET      aucune            index par tâche
    …:idx:modeles:fournisseur:<id>                   SET      aucune            index par fournisseur
    …:idx:modeles:statut:<statut>                    SET      aucune            index par statut
    …:idx:modeles:prix | contexte | qualite          ZSET     aucune            index triés
    …:idx:modeles:actifs:<tâche>:prix                ZSET     aucune            index combiné
    …:cle:<empreinte>                                HASH     ttl_profil        profil associé à une clé d'API
    …:app:<id>:modeles                               SET      ttl_profil        modèles autorisés
    …:quota:<empreinte>:<fenêtre>                    STRING   2 fenêtres        compteur d'appels
    …:budget:<équipe>:<mois>                         HASH     62 jours          plafond et montant engagé
    …:appels:en_cours                                ZSET     aucune            appels réservés, pas encore soldés
    …:cache:gen:<modèle>                             STRING   aucune            génération du cache d'un modèle
    …:cache:rep:<empreinte>                          STRING   ttl_cache         réponse réutilisable
    …:session:<id>                                   HASH     ttl_session       état d'une session d'agent
    …:session:<id>:messages                          LIST     ttl_session       derniers échanges
    …:sessions:actives                               ZSET     aucune            sessions par dernière activité
    …:classement:<nom>:<jour>                        ZSET     40 jours          palmarès du jour
    …:stats:heure:<AAAAMMJJHH> | …:stats:jour:<jour> HASH     2 j | 40 j        compteurs en direct
    …:recents:appels                                 LIST     aucune            derniers appels, bornée
    …:fournisseur:<id>:echecs                        STRING   60 s              échecs consécutifs
    …:fournisseur:<id>:suspendu                      STRING   durée_suspension  suspension en cours
    …:trace:<session>:ouverts                        HASH     ttl_session       spans en cours d'une exécution
    …:classement:outils | outils_ms | outils_erreurs:<jour>  ZSET  40 jours     appels, durée, erreurs par outil
    …:verrou:<nom>                                   STRING   quelques secondes réservation exclusive
    …:tmp:<nom>                                      SET/ZSET 30 s              résultats intermédiaires
"""

from __future__ import annotations

import uuid


class Cles:
    def __init__(self, prefixe: str = "aiguilleur"):
        self.p = prefixe

    # --- catalogue ---------------------------------------------------------------------------
    def modele(self, modele_id: str) -> str:
        return f"{self.p}:modele:{modele_id}"

    def idx_tache(self, tache: str) -> str:
        return f"{self.p}:idx:modeles:tache:{tache}"

    def idx_fournisseur(self, fournisseur_id: str) -> str:
        return f"{self.p}:idx:modeles:fournisseur:{fournisseur_id}"

    def idx_statut(self, statut: str) -> str:
        return f"{self.p}:idx:modeles:statut:{statut}"

    def idx_prix(self) -> str:
        return f"{self.p}:idx:modeles:prix"

    def idx_contexte(self) -> str:
        return f"{self.p}:idx:modeles:contexte"

    def idx_qualite(self) -> str:
        return f"{self.p}:idx:modeles:qualite"

    def idx_combine(self, tache: str) -> str:
        return f"{self.p}:idx:modeles:actifs:{tache}:prix"

    # --- contrôle d'un appel -----------------------------------------------------------------
    def profil(self, empreinte: str) -> str:
        return f"{self.p}:cle:{empreinte}"

    def app_modeles(self, app_id: str) -> str:
        return f"{self.p}:app:{app_id}:modeles"

    def quota(self, empreinte: str, fenetre: int) -> str:
        return f"{self.p}:quota:{empreinte}:{fenetre}"

    def quota_glissant(self, empreinte: str) -> str:
        return f"{self.p}:quota:glissant:{empreinte}"

    def budget(self, equipe_id: str, mois: str) -> str:
        return f"{self.p}:budget:{equipe_id}:{mois}"

    def en_cours(self) -> str:
        return f"{self.p}:appels:en_cours"

    # --- cache de réponses -------------------------------------------------------------------
    def cache_generation(self, modele_id: str) -> str:
        return f"{self.p}:cache:gen:{modele_id}"

    def cache_reponse(self, empreinte: str) -> str:
        return f"{self.p}:cache:rep:{empreinte}"

    # --- sessions ----------------------------------------------------------------------------
    def session(self, session_id) -> str:
        return f"{self.p}:session:{session_id}"

    def session_messages(self, session_id) -> str:
        return f"{self.p}:session:{session_id}:messages"

    def sessions_actives(self) -> str:
        return f"{self.p}:sessions:actives"

    # --- compteurs, classements, flux --------------------------------------------------------
    def classement(self, nom: str, jour: str) -> str:
        return f"{self.p}:classement:{nom}:{jour}"

    def stats_heure(self, heure: str) -> str:
        return f"{self.p}:stats:heure:{heure}"

    def stats_jour(self, jour: str) -> str:
        return f"{self.p}:stats:jour:{jour}"

    def recents(self) -> str:
        return f"{self.p}:recents:appels"

    # --- fournisseurs ------------------------------------------------------------------------
    def fournisseur_echecs(self, fournisseur_id: str) -> str:
        return f"{self.p}:fournisseur:{fournisseur_id}:echecs"

    def fournisseur_suspendu(self, fournisseur_id: str) -> str:
        return f"{self.p}:fournisseur:{fournisseur_id}:suspendu"

    def panne_simulee(self, fournisseur_id: str) -> str:
        return f"{self.p}:simulation:panne:{fournisseur_id}"

    # --- traces d'agents (partie 2) ----------------------------------------------------------
    def trace_ouverts(self, session_id) -> str:
        return f"{self.p}:trace:{session_id}:ouverts"

    # --- divers ------------------------------------------------------------------------------
    def verrou(self, nom: str) -> str:
        return f"{self.p}:verrou:{nom}"

    def tmp(self, nom: str) -> str:
        """Clé temporaire unique : deux recherches simultanées ne se marchent pas dessus."""
        return f"{self.p}:tmp:{nom}:{uuid.uuid4().hex[:12]}"
