"""Commandes ajoutées par la partie 2 (branchées dans cli.py).

    serveur                       API HTTP compatible OpenAI (http://127.0.0.1:8400/v1)
    cle --app <id>                clé de démonstration d'une application du jeu de données
    faux-fournisseur              fournisseur local qui parle les protocoles d'OpenAI et d'Anthropic
    connecteurs lister|inscrire   fournisseurs réels décrits dans un fichier de réglages
    agent                         exécute l'agent de démonstration et affiche sa trace
    trace [session]               arbre d'une trace d'agent ; sans identifiant, la dernière du jour
    outils                        appels d'outils du jour (Redis) et derniers appels d'un outil (Cassandra)
    charge                        essais de charge de l'API (résultats dans resultats/)
"""

from __future__ import annotations

import argparse
import os
import uuid
from datetime import date

from . import affichage as A
from .config import charger_fichier_env
from .connexions import Contexte
from .domaine import maintenant


# --- E1 : API et connecteurs -----------------------------------------------------------------------

def serveur(args) -> int:
    import uvicorn
    if args.attendre:
        os.environ["AIGUILLEUR_SERVEUR_ATTENDRE"] = "oui"
    if args.connecteurs:
        os.environ["AIGUILLEUR_CONNECTEURS"] = args.connecteurs
    uvicorn.run("aiguilleur.api.serveur:application_depuis_environnement", factory=True, host=args.hote,
                port=args.port, workers=args.travailleurs, log_level=args.journal, access_log=not args.sans_acces,
                timeout_graceful_shutdown=3)
    return 0


def cle(args) -> int:
    """Clé de démonstration (fictive, recalculable à partir de la graine du jeu de données), ou clé neuve.

    Les clés de démonstration se lisent dans le code : elles ne doivent jamais ouvrir l'accès à un
    fournisseur réel. Pour une application branchée sur de vrais modèles, délivrez une clé neuve
    (--nouvelle) : elle n'est affichée qu'une fois, les bases n'en gardent que l'empreinte.
    """
    if args.nouvelle:
        from .connexions import ouvrir
        from .services import administration
        ctx = ouvrir()
        try:
            print(administration.delivrer_cle(ctx, args.app, args.libelle))
        finally:
            ctx.fermer()
        return 0
    from .simulation.generateur import cle_de_demonstration
    print(cle_de_demonstration(args.app, graine=args.graine))
    return 0


def faux_fournisseur(args) -> int:
    from .connecteurs.faux_serveur import FauxFournisseur
    serveur_ = FauxFournisseur(args.port, args.cle, args.latence, args.statut, bavard=True)
    print(f"Faux fournisseur sur {serveur_.adresse} (Chat Completions et Messages), latence {args.latence} ms, "
          f"réponse {args.statut}", flush=True)
    try:
        serveur_.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        serveur_.server_close()
    return 0


def connecteurs(ctx: Contexte | None, args) -> int:
    from .connecteurs import registre
    if args.action == "lister":
        charger_fichier_env()
        A.titre(f"Fournisseurs réels décrits dans {args.fichier}")
        lignes = []
        for reglage, modeles in registre.lire(args.fichier, tarifs_obligatoires=False):
            cle = os.environ.get(reglage.variable_cle, "").strip()
            tarifs = ", ".join(f"{m.tarif.prix_entree} / {m.tarif.prix_sortie}" if m.tarif.prix_entree is not None
                               else "à renseigner" for m in modeles)
            lignes.append([reglage.fournisseur_id, reglage.protocole, reglage.adresse, reglage.variable_cle,
                           "présente" if cle else "absente", ", ".join(m.modele_id for m in modeles), tarifs])
        A.tableau(lignes, ["fournisseur", "protocole", "adresse", "variable de la clé", "clé", "modèles", "€/M tokens"],
                  largeurs_max={"adresse": 34, "modèles": 22})
        actif = os.environ.get(registre.VARIABLE, "").strip()
        A.note(f"{registre.VARIABLE} = {actif or '(non défini : tout reste simulé)'}")
        return 0
    bilan = registre.inscrire(ctx, args.fichier, tuple(args.app or ()))
    A.titre(f"Inscription au catalogue : {args.fichier}")
    A.fiche([("fournisseurs", bilan["fournisseurs"]), ("modèles (Cassandra, puis Redis)", bilan["modeles"]),
             ("applications autorisées", ", ".join(args.app) if args.app else "aucune")])
    if args.app:
        A.note("Les clés de démonstration du jeu de données sont publiques : pour appeler de vrais modèles, "
               "délivrez une clé neuve (./aiguilleur cle --app <application> --nouvelle).")
    return 0


# --- E3 : traces d'agents --------------------------------------------------------------------------

def _afficher_trace(ctx: Contexte, session_id: uuid.UUID) -> None:
    from .services import traces
    spans = traces.lire_spans(ctx, session_id)
    if not spans:
        A.note(f"aucun span pour la session {session_id}")
        return
    A.arbre_de_trace(traces.a_plat(traces.arbre(spans)))
    b = traces.bilan(spans)
    print()
    echecs = f"{b['erreurs']} échec" + ("s" if b["erreurs"] > 1 else "")
    A.note(f"{b['spans']} spans · {b['llm']} appels de modèle · {b['outils']} d'outils · {echecs} · "
           f"{b['tokens']} tokens · {A.cellule(b['cout'])} € · {b['duree_ms']} ms")


def agent(ctx: Contexte, args) -> int:
    from .connecteurs.registre import FournisseursMixtes
    from .services.passerelle import Passerelle
    from .simulation import agent as demo
    from .simulation.generateur import cle_de_demonstration
    passerelle = Passerelle(ctx, FournisseursMixtes(ctx, attendre=not args.sans_attente, acceleration=args.acceleration))
    cle = cle_de_demonstration(demo.APPLICATION)
    if args.bilan:
        A.titre(f"{args.executions} exécution(s) de l'agent de démonstration")
        lignes = []
    for i in range(args.executions):
        graine = None if args.graine is None else args.graine + i
        session_id = demo.executer(ctx, passerelle, cle, graine=graine)
        if not args.bilan:
            A.titre(f"Trace de l'exécution {session_id}")
            _afficher_trace(ctx, session_id)
            continue
        from .services import traces
        b = traces.bilan(traces.lire_spans(ctx, session_id))
        lignes.append([session_id, b["spans"], b["llm"], b["outils"], b["erreurs"], b["tokens"], b["cout"], b["duree_ms"]])
    if args.bilan:
        A.tableau(lignes, ["session", "spans", "modèle", "outils", "échecs", "tokens", "coût €", "ms"],
                  a_droite=("spans", "modèle", "outils", "échecs", "tokens", "coût €", "ms"))
    return 0


def trace(ctx: Contexte, args) -> int:
    from .cassandra_db import journal
    if args.session:
        session_id = uuid.UUID(args.session)
    else:
        jour = date.fromisoformat(args.jour) if args.jour else maintenant().date()
        dernieres = journal.sessions_de_l_application(ctx.db, args.app, jour, 1)
        if not dernieres:
            A.note(f"aucune session de {args.app} le {jour}")
            return 1
        session_id = dernieres[0].session_id
    A.titre(f"Trace de la session {session_id}")
    _afficher_trace(ctx, session_id)
    return 0


def outils(ctx: Contexte, args) -> int:
    from .cassandra_db import traces as traces_c
    from .redis_db import traces as traces_r
    jour = date.fromisoformat(args.jour) if args.jour else maintenant().date()
    A.titre(f"Outils appelés le {jour} (Redis, classements du jour)")
    lignes = traces_r.outils_du_jour(ctx.r, ctx.cles, jour.isoformat())
    A.tableau([[l["outil"], l["appels"], round(l["duree_moyenne_ms"], 1), l["erreurs"],
                f"{100 * l['erreurs'] / l['appels']:.0f} %" if l["appels"] else "—"] for l in lignes],
              ["outil", "appels", "durée moyenne (ms)", "échecs", "taux d'échec"],
              a_droite=("appels", "durée moyenne (ms)", "échecs", "taux d'échec"))
    if args.outil:
        A.sous_titre(f"Derniers appels de {args.outil} (Cassandra, spans_par_outil_jour)")
        A.requete("Cassandra", traces_c.APPELS_DE_L_OUTIL)
        A.tableau([[l.span_id, l.session_id, l.statut, l.duree_ms, l.erreur]
                   for l in traces_c.appels_de_l_outil(ctx.db, args.outil, jour, args.n)],
                  ["span", "session", "statut", "ms", "erreur"], a_droite=("ms",))
    return 0


# --- E4 : charge ----------------------------------------------------------------------------------

def charge(args) -> int:
    from .experiences import charge as essai
    return essai.lancer(args)


def vitrine(args) -> int:
    """Le site de relecture : enregistrer une exécution locale, puis construire les pages statiques."""
    if args.action == "enregistrer":
        from .vitrine import enregistrement
        enregistrement.enregistrer()
    else:
        from .vitrine import construction
        construction.construire()
    return 0


# --- analyse des arguments ------------------------------------------------------------------------

def ajouter(s: argparse._SubParsersAction) -> None:
    x = s.add_parser("serveur", help="API HTTP compatible OpenAI (partie 2)")
    x.add_argument("--hote", default="127.0.0.1")
    x.add_argument("--port", type=int, default=8400)
    x.add_argument("--travailleurs", type=int, default=1, help="processus uvicorn")
    x.add_argument("--attendre", action="store_true", help="les modèles simulés attendent leur durée (÷ 20)")
    x.add_argument("--connecteurs", help="fichier de réglages des fournisseurs réels (sinon AIGUILLEUR_CONNECTEURS)")
    x.add_argument("--journal", default="info", choices=["critical", "error", "warning", "info", "debug"])
    x.add_argument("--sans-acces", action="store_true", help="ne pas journaliser chaque requête")
    x = s.add_parser("cle", help="clé de démonstration d'une application (partie 2)")
    x.add_argument("--app", default="assistant-support")
    x.add_argument("--graine", type=int, default=42, help="graine du jeu de données chargé")
    x.add_argument("--nouvelle", action="store_true", help="délivre une clé neuve (affichée une seule fois)")
    x.add_argument("--libelle", default="clé délivrée en ligne de commande")
    x = s.add_parser("faux-fournisseur", help="fournisseur local de démonstration (partie 2)")
    x.add_argument("--port", type=int, default=9100)
    x.add_argument("--latence", type=int, default=0, help="ms avant de répondre")
    x.add_argument("--statut", type=int, default=200, help="code HTTP renvoyé (500, 529… pour une panne)")
    x.add_argument("--cle", default="cle-locale-de-demonstration")
    x = s.add_parser("connecteurs", help="fournisseurs réels (partie 2)")
    x.add_argument("action", choices=["lister", "inscrire"])
    x.add_argument("--fichier", default="config/connecteurs.exemple.toml")
    x.add_argument("--app", action="append", help="application à autoriser (répétable)")
    x = s.add_parser("agent", help="agent de démonstration tracé (partie 2)")
    x.add_argument("--executions", type=int, default=1)
    x.add_argument("--graine", type=int)
    x.add_argument("--sans-attente", action="store_true", help="les modèles simulés répondent sans attendre")
    x.add_argument("--bilan", action="store_true", help="une ligne par exécution au lieu de l'arbre")
    x.add_argument("--acceleration", type=float, default=20.0, help="durée simulée des modèles divisée par N (20)")
    x = s.add_parser("trace", help="arbre d'une trace d'agent (partie 2)")
    x.add_argument("session", nargs="?")
    x.add_argument("--app", default="agent-onboarding")
    x.add_argument("--jour")
    x = s.add_parser("outils", help="appels d'outils des agents (partie 2)")
    x.add_argument("--jour")
    x.add_argument("--outil")
    x.add_argument("-n", type=int, default=8)
    x = s.add_parser("charge", help="essais de charge de l'API (partie 2)")
    x.add_argument("--profil", default="complet", choices=["rapide", "complet"])
    x.add_argument("--duree", type=float, help="secondes par mesure (par défaut : selon le profil)")
    x.add_argument("--sans-figures", action="store_true")
    x.add_argument("--figures", action="store_true", help="refaire seulement les figures, depuis le CSV des mesures")
    x = s.add_parser("vitrine", help="site de relecture : enregistrer une exécution, construire les pages (partie 2)")
    x.add_argument("action", choices=["enregistrer", "construire"])


SANS_CONTEXTE = {"serveur": serveur, "cle": cle, "faux-fournisseur": faux_fournisseur, "charge": charge,
                 "vitrine": vitrine}
AVEC_CONTEXTE = {"connecteurs": connecteurs, "agent": agent, "trace": trace, "outils": outils}
