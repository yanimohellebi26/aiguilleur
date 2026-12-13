"""Ligne de commande d'Aiguilleur : `./aiguilleur <commande> [options]`.

    etat                          connexions, versions, contenu des deux bases
    schema creer|voir|supprimer   keyspace, type, tables, index (fichiers cql/)
    donnees generer|charger|controler
    redis initialiser|inventaire|vider
    verifier | reconcilier | consolider
    appel                         envoie un appel à la passerelle et affiche sa trace
    modele voir|chercher          fiche d'un modèle, recherche multicritère
    journal | usage | budget | classement
    trafic                        trafic simulé en direct
    scenario S1 … S11             scénarios d'intégration
    experience E1 … E6            expériences mesurées (banc d'essai à part, résultats dans resultats/)
    etude D1 … D5                 étude d'architecture distribuée (conteneurs jetables : grappe Cassandra,
                                  réplicas Redis, Sentinel, Redis Cluster)
    interface                     interface de démonstration (Streamlit, http://127.0.0.1:8501)

Partie 2 (voir cli_partie2.py) : serveur, faux-fournisseur, connecteurs, agent, trace, outils, charge,
vitrine.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from . import affichage as A
from . import argent, cli_partie2
from .cassandra_db import catalogue as catalogue_c
from .cassandra_db import comptes, en_date, journal, schema
from .config import RACINE, Config
from .connexions import Contexte, ouvrir, ouvrir_cassandra
from .domaine import Demande, instant_de, maintenant, mois_de
from .redis_db import catalogue as catalogue_r
from .redis_db import classements, controle, entretien, sessions
from .redis_db import fournisseurs as sante
from .services import ArretSimule, consolidation, consultation, synchronisation
from .services.passerelle import POINTS_D_ARRET, Passerelle


def _jour(texte: str | None) -> date:
    return date.fromisoformat(texte) if texte else maintenant().date()


def _e(micros: int | None) -> str:
    """Un montant en micro-euros, affiché en euros."""
    return "—" if micros is None else f"{A.cellule(argent.en_euros(micros))} €"


def _dossier(taille: str):
    return RACINE / "data" / taille


def montrer_les_tables(db, config) -> None:
    tables = schema.decrire(db, config)
    A.tableau([[t["table"], t["partition"], t["clustering"], t["colonnes"]] for t in tables],
              ["table", "clé de partition", "colonnes de clustering", "colonnes"])
    for t in tables:
        if t["index"] != "—":
            A.note(f"Index secondaire : {t['index']} sur la table {t['table']}.")


# --- état ------------------------------------------------------------------------------------------

def etat(ctx: Contexte, args) -> None:
    A.titre("État des deux bases")
    local = ctx.db.executer_brut("SELECT cluster_name, release_version, data_center, rack, partitioner FROM system.local").one()
    serveur = ctx.r.info("server")                     # diagnostic uniquement
    A.sous_titre("Connexions")
    A.fiche([
        ("Cassandra", f"{', '.join(ctx.config.cassandra_hotes)}:{ctx.config.cassandra_port} · version {local.release_version} · "
                      f"cluster « {local.cluster_name} » · {local.data_center}/{local.rack}"),
        ("  partitionneur", local.partitioner.rsplit(".", 1)[-1]),
        ("  keyspace", f"{ctx.config.keyspace} · réplication {schema.replication(ctx.db, ctx.config)}"),
        ("Redis", f"{ctx.config.redis_hote}:{ctx.config.redis_port} · base {ctx.config.redis_base} · version {serveur['redis_version']} · "
                  f"préfixe des clés « {ctx.config.prefixe} »"),
    ])
    A.sous_titre("Cassandra : tables du keyspace")
    montrer_les_tables(ctx.db, ctx.config)
    A.sous_titre("Redis : clés du projet, par famille")
    A.tableau([[f"{ctx.cles.p}:{f}", t, n] for f, t, n in entretien.inventaire(ctx.r, ctx.cles)], ["famille de clés", "type", "clés"])


# --- schéma ----------------------------------------------------------------------------------------

def schema_(args) -> None:
    config = Config.depuis_environnement()
    db = ouvrir_cassandra(config, keyspace=None)
    try:
        if args.action == "creer":
            A.titre(f"Création du schéma Cassandra (keyspace {config.keyspace})")
            debut = time.perf_counter()
            schema.creer(db, config)
            A.note(f"Schéma en place en {time.perf_counter() - debut:.1f} s.")
        if args.action == "supprimer":
            A.titre(f"Suppression du keyspace {config.keyspace}")
            schema.supprimer(db, config)
            A.note("Keyspace supprimé.")
            return
        A.titre(f"Schéma du keyspace {config.keyspace}")
        A.note(f"Réplication : {schema.replication(db, config)}")
        montrer_les_tables(db, config)
    finally:
        db.fermer()


# --- données ---------------------------------------------------------------------------------------

def donnees(args) -> None:
    from .simulation.chargement import charger, lire_csv, lire_json
    from .simulation.generateur import Generateur

    dossier = _dossier(args.taille)
    if args.action == "generer":
        A.titre(f"Génération du jeu de données « {args.taille} » (graine {args.graine})")
        debut = time.perf_counter()
        g = Generateur(args.taille, args.graine).generer()
        manifeste = g.ecrire(dossier)
        bilan = g.bilan()
        A.fiche([("période", f"du {manifeste['premier_jour']} au {manifeste['fin']}"),
                 ("volumes", manifeste["volumes"]),
                 ("appels par statut", bilan["par_statut"]),
                 ("incident simulé", f"{manifeste['incident']['fournisseur']}, le {manifeste['incident']['jour']} de "
                                     f"{manifeste['incident']['de']} h à {manifeste['incident']['a']} h"),
                 ("campagne d'essais", f"application banc-essai, le {manifeste['campagne']} (volume × 8)"),
                 ("dépense par équipe", {e: f"{c} €" for e, c in bilan["cout_par_equipe"].items()})])
        A.sous_titre(f"Fichiers écrits dans {dossier.relative_to(RACINE)}/ en {time.perf_counter() - debut:.1f} s")
        A.tableau([[nom, f"{(dossier / nom).stat().st_size / 1024:.0f} Ko", empreinte[:16] + "…"]
                   for nom, empreinte in manifeste["empreintes"].items()], ["fichier", "taille", "SHA-256"])
        return
    ctx = ouvrir()
    try:
        if args.action == "charger":
            A.titre(f"Chargement du jeu de données « {args.taille} » dans Cassandra")
            bilan = charger(ctx, dossier)
            A.sous_titre(f"Lignes écrites par table ({bilan.pop('secondes')} s, {ctx.db.nb_requetes} requêtes)")
            A.tableau([[table, n] for table, n in bilan.items()], ["table", "lignes"])
            return
        A.titre(f"Contrôle du chargement « {args.taille} » : le fichier d'origine face à Cassandra")
        import json
        manifeste = json.loads((dossier / "MANIFESTE.json").read_text(encoding="utf-8"))
        appels = lire_csv(dossier, "appels.csv")
        attendu: dict[tuple, int] = defaultdict(int)
        for a in appels:
            attendu[(a["app_id"], a["instant"][:10])] += 1
        lus = sum(journal.compter_appels(ctx.db, app, date.fromisoformat(jour)) for app, jour in attendu)
        en_trop = lus - len(appels)
        cout_fichier = sum(Decimal(a["cout"]) for a in appels)
        equipes = lire_json(dossier, "equipes.json")
        mois = sorted({a["instant"][:7] for a in appels})
        cout_usage = sum(l.cout for e in equipes for m in mois for l in journal.usage_de_l_equipe(ctx.db, e["equipe_id"], m)
                         if en_date(l.jour).isoformat() <= manifeste["dernier_jour"] and (l.app_id, en_date(l.jour).isoformat()) in attendu)
        A.tableau([
            ["fournisseurs", manifeste["volumes"]["fournisseurs"], len(catalogue_c.lister_fournisseurs(ctx.db)), ""],
            ["modèles", manifeste["volumes"]["modeles"], len(catalogue_c.tous_les_modeles(ctx.db)), ""],
            ["appels (somme de count(*) sur les partitions application-jour)", len(appels), lus,
             f"dont {en_trop} passés en direct depuis" if en_trop else ""],
            ["partitions application-jour", len(attendu), len(attendu), ""],
        ], ["donnée", "fichier", "Cassandra", "remarque"], largeurs_max={"donnée": 46})
        A.note(f"Dépense totale : {cout_fichier:.6f} € dans le fichier ; {cout_usage:.6f} € dans usage_par_equipe_mois "
               "(l'écart éventuel vient des appels passés en direct depuis le chargement, une fois consolidés).")
    finally:
        ctx.fermer()


# --- Redis -----------------------------------------------------------------------------------------

def redis_(ctx: Contexte, args) -> None:
    if args.action == "initialiser":
        A.titre("Initialisation de Redis à partir de Cassandra")
        bilan = synchronisation.initialiser_redis(ctx, args.jours)
        A.fiche([("catalogue", f"{bilan['catalogue']} fiches (HASH) et leurs index (SET, ZSET), en une transaction"),
                 ("budgets", f"{bilan['budgets']} équipes : plafond lu dans la table equipes, montant engagé recalculé depuis le journal"),
                 ("classements", f"{bilan['classements']} jours recalculés depuis usage_par_equipe_mois"),
                 ("durée", f"{bilan['secondes']} s")])
    elif args.action == "vider":
        A.titre("Suppression des clés du projet dans Redis")
        A.note(f"{entretien.vider(ctx.r, ctx.cles)} clés supprimées (préfixe « {ctx.cles.p}: » ; les autres clés de l'instance ne sont pas touchées).")
        return
    A.sous_titre("Clés du projet, par famille")
    A.tableau([[f"{ctx.cles.p}:{f}", t, n] for f, t, n in entretien.inventaire(ctx.r, ctx.cles)], ["famille de clés", "type", "clés"])


# --- accord entre les bases -----------------------------------------------------------------------

def verifier(ctx: Contexte, args) -> int:
    A.titre("Vérification de l'accord entre Cassandra et Redis")
    ecarts = synchronisation.verifier_catalogue(ctx)
    A.sous_titre(f"Catalogue : {len(ecarts)} écart(s)")
    for ecart in ecarts:
        print(f"  {ecart}")
    budgets = synchronisation.verifier_budgets(ctx)
    A.sous_titre("Budgets du mois : montant engagé dans Redis face à la dépense consignée dans Cassandra")
    A.tableau([[b["equipe_id"], _e(b["plafond"]), _e(b["depense_cassandra"]), _e(b["reserve"]), _e(b["engage_redis"]),
                "oui" if b["d_accord"] else "NON"] for b in budgets],
              ["équipe", "plafond", "dépense (Cassandra)", "réservé en cours", "engagé (Redis)", "d'accord"])
    en_cours = controle.appels_en_cours(ctx.r, ctx.cles)
    A.sous_titre(f"Réservations en attente de solde : {len(en_cours)}")
    for marqueur, instant in en_cours:
        print(f"  {marqueur}   depuis {time.time() - instant:.0f} s")
    return 1 if ecarts or en_cours or any(not b["d_accord"] for b in budgets) else 0


def reconcilier(ctx: Contexte, args) -> None:
    A.titre("Réconciliation : Redis est remis d'accord avec Cassandra")
    rapport = synchronisation.reconcilier(ctx, args.age)
    if "verrou" in rapport:
        A.note(rapport["verrou"])
        return
    A.sous_titre(f"Appels interrompus repris : {len(rapport['appels'])}")
    for action in rapport["appels"]:
        print(f"  {action}")
    A.sous_titre(f"Écarts de catalogue corrigés : {len(rapport['catalogue'])}")
    for ecart in rapport["catalogue"]:
        print(f"  {ecart}")
    A.sous_titre(f"Budgets recalculés : {len(rapport['budgets'])}")
    for b in rapport["budgets"]:
        print(f"  {b['equipe_id']} : Redis disait {_e(b['engage_redis'] or 0)}, Cassandra {_e(b['depense_cassandra'] + b['reserve'])}")


def consolider(ctx: Contexte, args) -> None:
    jour = _jour(args.jour)
    A.titre(f"Consolidation de l'usage du {jour}")
    requetes = ctx.db.nb_requetes
    bilan = consolidation.consolider_jour(ctx, jour)
    A.note(f"{bilan['appels']} appels lus dans les partitions du jour, {bilan['lignes']} lignes écrites dans "
           f"usage_par_equipe_mois, dépense {bilan['cout']} € ({ctx.db.nb_requetes - requetes} requêtes).")


# --- appel -----------------------------------------------------------------------------------------

def appel(ctx: Contexte, args) -> None:
    from .simulation.generateur import cle_de_demonstration
    cle = args.cle or cle_de_demonstration(args.app)
    A.titre(f"Appel de l'application {args.app}" + (f", arrêt simulé « {args.arret} »" if args.arret else ""))
    d = Demande(cle, args.prompt, modele=args.modele, tache=args.tache, temperature=args.temperature,
                sortie_max=args.sortie_max, tokens_contexte=args.contexte)
    from .connecteurs.registre import FournisseursMixtes      # simulé, sauf connecteurs activés (partie 2)
    try:
        rep = Passerelle(ctx, FournisseursMixtes(ctx)).traiter(d, args.arret)
    except ArretSimule as arret:
        rep = arret.reponse
        A.trace(rep.trace)
        A.note(str(arret))
        return
    if not args.sans_trace:
        A.trace(rep.trace)
    A.verdict(rep)
    if rep.texte and args.texte:
        A.note(rep.texte[:300])


# --- catalogue -------------------------------------------------------------------------------------

def modele(ctx: Contexte, args) -> None:
    if args.action == "voir":
        A.titre(f"Fiche du modèle {args.id}")
        fiche = catalogue_r.lire_fiche(ctx.r, ctx.cles, args.id)
        A.requete("Redis", f"HGETALL {ctx.cles.modele(args.id)}")
        A.fiche(list(fiche.items()) or [("résultat", "modèle absent de Redis")])
        m = catalogue_c.lire_modele(ctx.db, args.id)
        A.requete("Cassandra", "SELECT * FROM modeles WHERE modele_id = ?")
        if m:
            tarif = catalogue_c.date_du_tarif(ctx.db, args.id)
            A.fiche([("fournisseur", m.fournisseur_id), ("version", m.version), ("statut", m.statut), ("tâches (SET)", m.taches),
                     ("tarif (type tarif)", f"{m.tarif.prix_entree} / {m.tarif.prix_sortie} {m.tarif.devise} par million de tokens"),
                     ("tarif écrit le", tarif[1].strftime("%d/%m/%Y %H:%M:%S") if tarif else "—"),
                     ("secours (LIST)", m.secours)])
        return
    A.titre("Recherche de modèles")
    criteres = catalogue_r.Criteres(
        taches=tuple(args.tache or ()), fournisseur=args.fournisseur, statut=None if args.tous_statuts else "actif",
        prix_max=args.prix_max, contexte_min=args.contexte_min, qualite_min=args.qualite_min,
        autorises_pour=args.app, tri=args.tri, limite=args.limite)
    debut = time.perf_counter()
    resultats = catalogue_r.rechercher(ctx.r, ctx.cles, criteres)
    duree = (time.perf_counter() - debut) * 1000
    A.note(f"Critères : {', '.join(f'{k}={v}' for k, v in vars(criteres).items() if v not in (None, (), 'prix', 10))} · tri par {args.tri}")
    lignes = []
    for identifiant, score in resultats:
        nom, fournisseur, taches, contexte, qualite, pe, ps = catalogue_r.lire_champs(
            ctx.r, ctx.cles, identifiant, "nom", "fournisseur_id", "taches", "fenetre_contexte", "qualite", "prix_entree", "prix_sortie")
        lignes.append([identifiant, fournisseur, taches, int(contexte), int(qualite), f"{pe} / {ps}", score])
    A.tableau(lignes, ["modèle", "fournisseur", "tâches", "contexte", "qualité", "tarif entrée / sortie", args.tri],
              largeurs_max={"tâches": 30})
    A.note(f"{len(resultats)} résultat(s) en {duree:.2f} ms : intersection d'index dans Redis, sans lire aucune fiche "
           "avant d'avoir le résultat.")


# --- journal, usage, budget, classements ----------------------------------------------------------

def journal_(ctx: Contexte, args) -> None:
    if args.appel:
        ligne = journal.lire_appel(ctx.db, uuid.UUID(args.appel))
        A.titre(f"Appel {args.appel}")
        A.requete("Cassandra", "SELECT * FROM appels_par_id WHERE appel_id = ?")
        if ligne is None:
            A.note("Aucun appel ne porte cet identifiant.")
            return
        A.fiche([(c, getattr(ligne, c)) for c in ligne._fields if getattr(ligne, c) is not None]
                + [("instant (lu dans le timeuuid)", instant_de(ligne.appel_id).strftime("%d/%m/%Y %H:%M:%S.%f")[:-3]),
                   ("texte conservé encore", f"{journal.duree_restante_du_texte(ctx.db, ligne.appel_id)} s")])
        return
    if args.session:
        A.titre(f"Étapes de la session {args.session}")
        A.requete("Cassandra", "SELECT … FROM appels_par_session WHERE session_id = ?")
        A.tableau([[e.etape, instant_de(e.appel_id).strftime("%H:%M:%S"), e.acteur, e.modele_servi, e.statut,
                    e.tokens_entree + e.tokens_sortie, e.cout] for e in journal.etapes_de_la_session(ctx.db, uuid.UUID(args.session))],
                  ["étape", "instant", "acteur", "modèle", "statut", "tokens", "coût €"])
        return
    jour = _jour(args.jour)
    if args.modele:
        A.titre(f"Appels du modèle {args.modele} le {jour}" + (f", statut {args.statut}" if args.statut else ""))
        A.requete("Cassandra", "SELECT … FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ?"
                               + (" AND statut = ?" if args.statut else "") + " LIMIT ?")
        A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.statut, l.app_id, l.tokens_entree + l.tokens_sortie, l.cout,
                    l.latence_ms, l.erreur] for l in journal.appels_du_modele(ctx.db, args.modele, jour, args.statut, args.n)],
                  ["instant", "statut", "application", "tokens", "coût €", "durée ms", "erreur"], largeurs_max={"erreur": 40})
        return
    A.titre(f"Derniers appels de l'application {args.app} le {jour}")
    A.requete("Cassandra", "SELECT … FROM appels_par_application_jour WHERE app_id = ? AND jour = ? LIMIT ?")
    A.tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut, l.tokens_entree, l.tokens_sortie, l.cout,
                l.latence_ms, "oui" if l.session_id else ""] for l in journal.appels_de_l_application(ctx.db, args.app, jour, args.n)],
              ["instant", "modèle", "statut", "entrée", "sortie", "coût €", "durée ms", "session"])
    A.note(f"{journal.compter_appels(ctx.db, args.app, jour)} appels dans la partition ({args.app}, {jour}).")


def usage(ctx: Contexte, args) -> None:
    mois = args.mois or mois_de(maintenant())
    A.titre(f"Usage de l'équipe {args.equipe} en {mois}")
    A.requete("Cassandra", "SELECT … FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ?")
    lignes = journal.usage_de_l_equipe(ctx.db, args.equipe, mois)
    par: dict[str, list] = defaultdict(lambda: [0, 0, 0, 0, Decimal(0)])
    for l in lignes:
        cle = {"application": l.app_id, "modele": l.modele_id, "jour": en_date(l.jour).isoformat()}[args.par]
        t = par[cle]
        t[0] += l.appels
        t[1] += l.appels_cache
        t[2] += l.erreurs
        t[3] += l.tokens_entree + l.tokens_sortie
        t[4] += l.cout
    A.tableau([[cle, *t[:4], t[4]] for cle, t in sorted(par.items(), key=lambda x: -x[1][4] if args.par != "jour" else x[0])],
              [args.par, "appels", "dont cache", "erreurs", "tokens", "coût €"])
    A.note(f"{len(lignes)} lignes lues dans une seule partition ; total {sum(l.cout for l in lignes)} € "
           f"pour {sum(l.appels for l in lignes)} appels (regroupement fait par l'application).")


def budget(ctx: Contexte, args) -> None:
    mois = mois_de(maintenant())
    A.titre(f"Budgets des équipes pour {mois}")
    lignes = []
    for equipe in comptes.lister_equipes(ctx.db):
        b = controle.lire_budget(ctx.r, ctx.cles, equipe.equipe_id, mois)
        engage = b.get("engage")
        lignes.append([equipe.equipe_id, f"{A.cellule(equipe.budget_mensuel)} €", _e(engage),
                       "—" if engage is None else f"{100 * engage / max(1, b['plafond']):.1f} %", b.get("appels", 0)])
    A.tableau(lignes, ["équipe", "plafond (Cassandra)", "engagé (Redis)", "consommé", "appels soldés en direct"])


def classement(ctx: Contexte, args) -> None:
    jours = [(maintenant().date() - timedelta(days=i)).isoformat() for i in range(args.jours)]
    A.titre(f"Classements sur {args.jours} jour(s), jusqu'au {jours[0]}")
    for nom, titre, unite in ((classements.MODELES_APPELS, "Modèles les plus appelés", "appels"),
                              (classements.MODELES_COUT, "Modèles les plus coûteux", "€"),
                              (classements.APPS_COUT, "Applications les plus consommatrices", "€")):
        A.sous_titre(titre)
        A.requete("Redis", f"ZUNIONSTORE tmp {len(jours)} {ctx.cles.classement(nom, '<jour>')} … ; ZRANGE tmp 0 {args.n - 1} REV WITHSCORES")
        A.tableau([[rang, membre, int(score) if unite == "appels" else argent.en_euros(int(score))]
                   for rang, (membre, score) in enumerate(classements.palmares(ctx.r, ctx.cles, nom, jours, args.n), start=1)],
                  ["rang", "membre", unite])


def trafic(ctx: Contexte, args) -> None:
    from .simulation import trafic as simulateur
    A.titre(f"Trafic simulé : {args.appels} appels, {args.fils} clients simultanés")
    bilan = simulateur.lancer(ctx, args.appels, args.fils, args.graine, attendre=args.attendre)
    A.fiche([("appels traités", f"{bilan['appels']} en {bilan['secondes']} s ({bilan['appels_par_seconde']} appels/s)"),
             ("verdicts", bilan["verdicts"]), ("motifs de refus", bilan["motifs"] or "aucun"),
             ("dépense", f"{bilan['cout']} €"),
             ("temps passerelle", f"médiane {bilan['passerelle_ms_mediane']} ms · 95e centile {bilan['passerelle_ms_p95']} ms · "
                                  f"maximum {bilan['passerelle_ms_max']} ms")])
    A.sous_titre("État des fournisseurs et sessions actives (Redis)")
    fournisseurs = [f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db)]
    A.tableau([[f, e["echecs"], f"{e['suspendu']} s" if e["suspendu"] else "non"] for f, e in sante.etat(ctx.r, ctx.cles, fournisseurs).items()],
              ["fournisseur", "échecs récents", "suspendu"])
    A.note(f"{len(sessions.actives(ctx.r, ctx.cles, ctx.config.ttl_session))} session(s) active(s).")


def scenario(ctx: Contexte, args) -> None:
    from .scenarios import SCENARIOS
    noms = list(SCENARIOS) if args.nom.lower() == "tous" else [args.nom.upper()]
    for nom in noms:
        SCENARIOS[nom](ctx)


def experience(args) -> int:
    from .experiences import MODULES, lancer
    noms = list(MODULES) if args.nom.lower() == "toutes" else [args.nom.upper()]
    inconnues = [n for n in noms if n not in MODULES]
    if inconnues:
        print(f"expérience inconnue : {', '.join(inconnues)} (choix : {', '.join(MODULES)}, toutes)")
        return 2
    lancer(noms)
    return 0


def interface(args) -> int:
    """Lance Streamlit avec le Python du projet, puis ouvre le navigateur dès que le serveur répond.

    C'est cette commande, et non Streamlit, qui ouvre la page (d'où --server.headless) : elle sait
    quand le serveur répond et peut s'en abstenir (--sans-navigateur). Ctrl-C arrête le serveur.
    """
    import signal
    import subprocess
    import urllib.request
    import webbrowser

    adresse = f"http://127.0.0.1:{args.port}"
    serveur = subprocess.Popen([sys.executable, "-m", "streamlit", "run", str(RACINE / "interface" / "app.py"),
                                "--server.port", str(args.port), "--server.headless", "true"],
                               cwd=RACINE)                    # .streamlit/ est lu dans le dossier courant
    try:
        for _ in range(120):
            if serveur.poll() is not None:                 # port occupé, module manquant… : Streamlit l'a écrit
                return serveur.returncode
            try:
                urllib.request.urlopen(f"{adresse}/_stcore/health", timeout=1)
                break
            except OSError:
                time.sleep(0.5)
        if not args.sans_navigateur:
            webbrowser.open(adresse)
        return serveur.wait()
    except KeyboardInterrupt:
        try:
            return serveur.wait(timeout=3)                 # Ctrl-C au terminal : Streamlit l'a reçu aussi
        except subprocess.TimeoutExpired:
            serveur.send_signal(signal.SIGINT)             # signal adressé à cette commande seule (timeout, kill)
            return serveur.wait()


def etude(args) -> int:
    from .etude import MODULES, lancer
    noms = list(MODULES) if args.nom.lower() == "toutes" else [args.nom.upper()]
    inconnues = [n for n in noms if n not in MODULES]
    if inconnues:
        print(f"démonstration inconnue : {', '.join(inconnues)} (choix : {', '.join(MODULES)}, toutes)")
        return 2
    lancer(noms, garder=args.garder)
    return 0


# --- analyse des arguments ------------------------------------------------------------------------

def analyseur() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aiguilleur", description="Aiguilleur — passerelle LLM sur Cassandra et Redis")
    s = p.add_subparsers(dest="commande", required=True, metavar="commande")
    s.add_parser("etat", help="connexions, versions, contenu des deux bases")
    x = s.add_parser("schema", help="schéma Cassandra")
    x.add_argument("action", choices=["creer", "voir", "supprimer"])
    x = s.add_parser("donnees", help="jeu de données")
    x.add_argument("action", choices=["generer", "charger", "controler"])
    x.add_argument("--taille", default="moyen", choices=["petit", "moyen", "grand"])
    x.add_argument("--graine", type=int, default=42)
    x = s.add_parser("redis", help="contenu de Redis")
    x.add_argument("action", choices=["initialiser", "inventaire", "vider"])
    x.add_argument("--jours", type=int, default=7, help="jours de classements à reconstruire")
    s.add_parser("verifier", help="écarts entre les deux bases")
    x = s.add_parser("reconcilier", help="répare les écarts")
    x.add_argument("--age", type=float, default=0.0, help="ne reprendre que les réservations plus vieilles que N secondes")
    x = s.add_parser("consolider", help="recalcule l'usage d'un jour")
    x.add_argument("--jour")
    x = s.add_parser("appel", help="envoie un appel à la passerelle")
    x.add_argument("--app", default="assistant-support")
    x.add_argument("--cle", help="clé d'API (par défaut : la clé de démonstration de l'application)")
    x.add_argument("--modele")
    x.add_argument("--tache", default="dialogue")
    x.add_argument("--prompt", default="Comment faire pour réinitialiser son mot de passe ?")
    x.add_argument("--temperature", type=float, default=0.0)
    x.add_argument("--sortie-max", type=int, default=256, dest="sortie_max")
    x.add_argument("--contexte", type=int, default=0, help="tokens de contexte joints")
    x.add_argument("--arret", choices=list(POINTS_D_ARRET))
    x.add_argument("--sans-trace", action="store_true")
    x.add_argument("--texte", action="store_true", help="affiche le début de la réponse")
    x = s.add_parser("modele", help="catalogue des modèles")
    x.add_argument("action", choices=["voir", "chercher"])
    x.add_argument("id", nargs="?", default="aquilon-moyen")
    x.add_argument("--tache", action="append")
    x.add_argument("--fournisseur")
    x.add_argument("--prix-max", type=float, dest="prix_max")
    x.add_argument("--contexte-min", type=int, dest="contexte_min")
    x.add_argument("--qualite-min", type=int, dest="qualite_min")
    x.add_argument("--app", help="restreint aux modèles autorisés pour cette application")
    x.add_argument("--tri", default="prix", choices=["prix", "qualite", "contexte"])
    x.add_argument("--limite", type=int, default=10)
    x.add_argument("--tous-statuts", action="store_true")
    x = s.add_parser("journal", help="journal des appels")
    x.add_argument("--app", default="assistant-support")
    x.add_argument("--modele")
    x.add_argument("--statut")
    x.add_argument("--jour")
    x.add_argument("--appel")
    x.add_argument("--session")
    x.add_argument("-n", type=int, default=10)
    x = s.add_parser("usage", help="usage consolidé d'une équipe")
    x.add_argument("--equipe", default="recherche")
    x.add_argument("--mois")
    x.add_argument("--par", default="application", choices=["application", "modele", "jour"])
    s.add_parser("budget", help="budgets des équipes")
    x = s.add_parser("classement", help="palmarès")
    x.add_argument("--jours", type=int, default=7)
    x.add_argument("-n", type=int, default=5)
    x = s.add_parser("trafic", help="trafic simulé en direct")
    x.add_argument("--appels", type=int, default=200)
    x.add_argument("--fils", type=int, default=4)
    x.add_argument("--graine", type=int)
    x.add_argument("--attendre", action="store_true", help="attendre réellement la durée simulée des modèles (÷ 20)")
    x = s.add_parser("scenario", help="scénarios d'intégration S1 à S11")
    x.add_argument("nom", help="S1 … S11, ou « tous »")
    x = s.add_parser("experience", help="expériences mesurées E1 à E6")
    x.add_argument("nom", help="E1 … E6, ou « toutes »")
    x = s.add_parser("etude", help="étude d'architecture distribuée D1 à D5")
    x.add_argument("nom", help="D1 … D5, ou « toutes »")
    x.add_argument("--garder", action="store_true", help="laisser les conteneurs en marche à la fin")
    x = s.add_parser("interface", help="interface de démonstration (Streamlit)")
    x.add_argument("--port", type=int, default=8501)
    x.add_argument("--sans-navigateur", action="store_true", help="ne pas ouvrir le navigateur")
    cli_partie2.ajouter(s)
    return p


COMMANDES = {"etat": etat, "redis": redis_, "verifier": verifier, "reconcilier": reconcilier, "consolider": consolider,
             "appel": appel, "modele": modele, "journal": journal_, "usage": usage, "budget": budget,
             "classement": classement, "trafic": trafic, "scenario": scenario}


def principal(argv: list[str] | None = None) -> int:
    args = analyseur().parse_args(argv)
    if args.commande == "schema":
        schema_(args)
        return 0
    if args.commande == "donnees":
        donnees(args)
        return 0
    if args.commande == "experience":
        return experience(args)
    if args.commande == "etude":
        return etude(args)
    if args.commande == "interface":
        return interface(args)
    if args.commande in cli_partie2.SANS_CONTEXTE:
        return cli_partie2.SANS_CONTEXTE[args.commande](args)
    ctx = ouvrir()
    try:
        if args.commande in cli_partie2.AVEC_CONTEXTE:
            return cli_partie2.AVEC_CONTEXTE[args.commande](ctx, args) or 0
        return COMMANDES[args.commande](ctx, args) or 0
    finally:
        ctx.fermer()


if __name__ == "__main__":
    sys.exit(principal())
