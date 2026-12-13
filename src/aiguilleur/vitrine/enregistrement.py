"""Enregistre une vraie exécution locale pour le site de relecture.

Le site publié n'a ni Cassandra ni Redis derrière lui : il rejoue ce fichier. On le produit ici, sur un banc
à part (keyspace `aiguilleur_vitrine`, base Redis 12) chargé avec le jeu de données « moyen » : la
passerelle traite de vrais appels, le simulateur envoie du trafic pendant une panne, l'agent de
démonstration laisse ses traces, le laboratoire arrête la passerelle à chaque point possible. On garde ce
que les écrans de l'interface affichent, puis on supprime le banc.

Le fichier ne contient ni clé d'API ni secret : `verifier_publiable` le contrôle avant l'écriture.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from aiguilleur import argent
from aiguilleur.cassandra_db import catalogue as catalogue_c
from aiguilleur.cassandra_db import comptes, en_date, journal, schema
from aiguilleur.cassandra_db import traces as traces_c
from aiguilleur.domaine import Demande, instant_de, maintenant, mois_de
from aiguilleur.empreintes import compter_tokens
from aiguilleur.experiences.banc import fermer_banc, ouvrir_banc
from aiguilleur.redis_db import classements, controle, entretien, sessions
from aiguilleur.redis_db import fournisseurs as sante
from aiguilleur.redis_db import traces as traces_r
from aiguilleur.scenarios import marqueur_de, preparer_le_laboratoire, simultanement
from aiguilleur.services import ArretSimule, administration, consultation, synchronisation, traces
from aiguilleur.services.passerelle import POINTS_D_ARRET, Passerelle
from aiguilleur.simulation import agent as demo
from aiguilleur.simulation import trafic as simulateur
from aiguilleur.simulation.fournisseurs import FournisseursSimules
from aiguilleur.simulation.generateur import APPLICATIONS, cle_de_demonstration
from aiguilleur.vitrine import panneau

RACINE = Path(__file__).resolve().parents[3]
FICHIER = RACINE / "site" / "enregistrement.json"
KEYSPACE, BASE_REDIS, PREFIXE = "aiguilleur_vitrine", 12, "aiguilleur"
APPS = {a["app_id"]: a for a in APPLICATIONS}
INTERDITS = [(re.compile(r"oct_[a-z0-9-]+_[0-9a-f]{6,}"), "clé d'API de démonstration"),
             (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "adresse électronique"),
             (re.compile(r"(?i)(mot_de_passe|password|secret|token)\s*[=:]\s*\S{6,}"), "secret")]


def _f(x) -> float | None:
    return None if x is None else float(x)


def _micros(x) -> int | None:
    return None if x is None else argent.en_micros(Decimal(x))


def _reponse(rep, arret: str | None = None) -> dict:
    return {"verdict": rep.verdict, "motif": rep.motif, "modele_servi": rep.modele_servi,
            "fournisseur": rep.fournisseur_id, "tokens": [rep.tokens_entree, rep.tokens_sortie],
            "cout_micros": _micros(rep.cout), "passerelle_ms": round(rep.passerelle_ms, 2),
            "quota_restant": rep.quota_restant, "budget_restant": _f(rep.budget_restant),
            "latence_ms": rep.latence_ms, "essais": list(rep.essais), "texte": rep.texte,
            "trace": [{"base": o.base, "operation": o.operation, "resultat": o.resultat, "ms": round(o.duree_ms, 2)}
                      for o in rep.trace],
            "panneau": panneau.svg(panneau.depuis_reponse(rep, arret))}


def _euros(micros_ou_decimal) -> str:
    if micros_ou_decimal is None:
        return "—"
    x = argent.en_euros(micros_ou_decimal) if isinstance(micros_ou_decimal, int) else Decimal(micros_ou_decimal)
    return f"{x:.6f} €".replace(".", ",")


def _engage(ctx, equipe_id: str) -> int:
    return controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois_de(maintenant())).get("engage", 0)


def _etat_de_l_appel(ctx, appel_id, app_id: str, equipe_id: str) -> dict:
    """Comme l'écran Console : ce que chaque base contient au sujet de l'appel."""
    jour = instant_de(appel_id).date()
    ligne = journal.lire_appel(ctx.db, appel_id)
    par_app = journal.lire_appel_de_l_application(ctx.db, app_id, jour, appel_id)
    budget = controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois_de(jour))
    return {
        "redis": [[ctx.cles.budget(equipe_id, mois_de(jour)),
                   f"engagé {_euros(budget.get('engage'))} sur {_euros(budget.get('plafond'))}"],
                  [ctx.cles.en_cours(), "marqueur présent : réservation non soldée" if marqueur_de(ctx, appel_id)
                   else "aucun marqueur pour cet appel"]],
        "cassandra": [["appels_par_id", "aucune ligne" if ligne is None else
                       f"statut {ligne.statut}, {ligne.modele_servi or ligne.modele_demande or '—'}, coût {_euros(ligne.cout)}"],
                      [f"appels_par_application_jour ({app_id}, {jour})",
                       "aucune ligne" if par_app is None else f"statut {par_app.statut}"]]}


# --- console ---------------------------------------------------------------------------------------------

def console(ctx) -> list[dict]:
    passerelle = Passerelle(ctx)
    cas = []

    def envoyer(cle_cas: str, titre: str, app_id: str, prompt: str, modele: str | None = None,
                temperature: float | None = None, arret: str | None = None, contexte: int = 0) -> dict:
        a = APPS[app_id]
        d = Demande(cle_de_demonstration(app_id), prompt, modele=modele, tache=a["tache"],
                    temperature=a["temperature"] if temperature is None else temperature,
                    sortie_max=int(a["sortie_max"]), tokens_contexte=contexte)
        message = ""
        try:
            rep = passerelle.traiter(d, arret)
        except ArretSimule as erreur:
            rep, message = erreur.reponse, str(erreur)
        resultat = {"cle": cle_cas, "titre": titre, "message": message, "arret": arret,
                    "demande": {"application": app_id, "modele": modele or "le moins cher pour la tâche",
                                "tache": d.tache, "temperature": d.temperature, "sortie_max": d.sortie_max,
                                "contexte": contexte, "prompt": prompt},
                    **_reponse(rep, arret),
                    "bases": _etat_de_l_appel(ctx, rep.appel_id, app_id, a["equipe_id"]) if rep.appel_id else None}
        cas.append(resultat)
        print(f"  console : {titre} -> {rep.verdict} {rep.motif or rep.modele_servi or ''}")
        return resultat

    question = "Comment modifier l'adresse de facturation de mon compte ?"
    envoyer("servi", "Servi par un fournisseur", "assistant-support", question, temperature=0.0)
    envoyer("cache", "Même requête, servie par le cache", "assistant-support", question, temperature=0.0)
    autorises = set(comptes.lire_application(ctx.db, "assistant-support").modeles_autorises or ())
    interdit = next(m.modele_id for m in sorted(catalogue_c.tous_les_modeles(ctx.db), key=lambda m: -m.qualite)
                    if m.modele_id not in autorises)
    envoyer("refus", "Refusé : modèle non autorisé", "assistant-support",
            "Rédige une réponse détaillée au client sur sa facture de novembre.", modele=interdit)
    # sql-copilote a le droit de passer de boree-code à fortuna-code : on met boree en panne
    sante.declarer_panne(ctx.r, ctx.cles, "boree", 60)
    envoyer("repli", "Repli pendant une panne du fournisseur", "sql-copilote",
            "Écris la requête SQL du chiffre d'affaires par mois et par région.", modele="boree-code")
    sante.reparer(ctx.r, ctx.cles, "boree")
    sante.lever_suspension(ctx.r, ctx.cles, "boree")
    envoyer("arret", "Arrêt simulé après la réponse du fournisseur", "assistant-support",
            "Puis-je payer par prélèvement ?", temperature=0.7, arret="apres_fournisseur")
    synchronisation.reprendre_les_appels_interrompus(ctx)
    return cas


# --- trafic en direct ------------------------------------------------------------------------------------

def trafic(ctx, appels: int = 420, fils: int = 6, panne: str = "aquilon") -> dict:
    """Envoie du trafic en tâche de fond, met un fournisseur en panne, relève Redis chaque seconde."""
    jour = maintenant().date().isoformat()
    fournisseurs = [f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db)]
    sortie: dict = {}

    def travail():
        sortie["bilan"] = simulateur.lancer(ctx, appels, fils, graine=11, attendre=True, acceleration=5)

    fil = threading.Thread(target=travail, daemon=True)
    releves, panne_posee, debut = [], None, time.time()
    fil.start()
    while True:
        t = time.time() - debut
        if panne_posee is None and t >= 5:
            sante.declarer_panne(ctx.r, ctx.cles, panne, 25)
            panne_posee = round(t, 1)
        s = classements.stats_jour(ctx.r, ctx.cles, jour)
        releves.append({
            "t": round(t, 2), **{k: int(s.get(k, 0)) for k in ("appels", "ok", "cache", "refus", "erreurs", "interrompus")},
            "tokens_economises": int(s.get("tokens_economises", 0)), "micros_economises": int(s.get("micros_economises", 0)),
            "recents": [[x["instant"], x["app_id"], x["modele"], x["statut"], x["tokens"], x["cout"]]
                        for x in classements.recents(ctx.r, ctx.cles, 10)],
            "fournisseurs": sante.etat(ctx.r, ctx.cles, fournisseurs),
            "sessions": len(sessions.actives(ctx.r, ctx.cles, ctx.config.ttl_session))})
        if not fil.is_alive():
            break
        time.sleep(1.0)
    fil.join()
    for f in fournisseurs:                      # les écrans suivants partent de fournisseurs disponibles
        sante.reparer(ctx.r, ctx.cles, f)
        sante.lever_suspension(ctx.r, ctx.cles, f)
    b = sortie["bilan"]
    print(f"  trafic : {b['appels']} appels en {b['secondes']} s, {len(releves)} relevés, verdicts {b['verdicts']}")
    return {"jour": jour, "appels": appels, "clients": fils, "panne": {"fournisseur": panne, "a": panne_posee, "duree": 25},
            "seuil_echecs": ctx.config.seuil_echecs, "releves": releves,
            "bilan": {k: (float(v) if isinstance(v, Decimal) else v) for k, v in b.items()}}


# --- historique ------------------------------------------------------------------------------------------

def historique(ctx) -> dict:
    aujourd_hui = maintenant().date()
    hier = aujourd_hui - timedelta(days=1)
    while hier.weekday() >= 5:                  # un jour ouvré complet : le trafic du jeu de données suit la semaine
        hier -= timedelta(days=1)
    applications = {}
    for a in APPLICATIONS:
        lignes = journal.appels_de_l_application(ctx.db, a["app_id"], hier, 100_000)
        if not lignes:
            continue
        par_heure = defaultdict(Counter)
        for l in lignes:
            par_heure[instant_de(l.appel_id).hour][l.statut] += 1
        applications[a["app_id"]] = {
            "type": a["type"], "equipe": a["equipe_id"], "total": len(lignes),
            "par_heure": [{"heure": h, **par_heure[h]} for h in range(24)],
            "derniers": [[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut, l.tokens_entree,
                          l.tokens_sortie, _f(l.cout or 0), l.latence_ms, bool(l.session_id)]
                         for l in journal.appels_de_l_application(ctx.db, a["app_id"], hier, 12)]}
    mois = mois_de(aujourd_hui)
    equipes = {}
    for e in comptes.lister_equipes(ctx.db):
        if e.equipe_id == "labo":
            continue
        lignes = journal.usage_de_l_equipe(ctx.db, e.equipe_id, mois)
        equipes[e.equipe_id] = {
            "budget": _f(e.budget_mensuel),
            "lignes": [[f"{en_date(l.jour):%Y-%m-%d}", l.app_id, l.modele_id, l.appels, l.appels_cache, l.erreurs,
                        l.tokens_entree + l.tokens_sortie, _f(l.cout)] for l in lignes]}
    # la tranche d'erreurs la plus fournie des quinze derniers jours (aujourd'hui : la panne rejouée dans Trafic)
    incident = None
    for i in range(0, 15):
        jour = aujourd_hui - timedelta(days=i)
        for m in catalogue_c.tous_les_modeles(ctx.db):
            erreurs = journal.appels_du_modele(ctx.db, m.modele_id, jour, "erreur", 500)
            if erreurs and (incident is None or len(erreurs) > incident["n"]):
                incident = {"modele": m.modele_id, "jour": jour.isoformat(), "n": len(erreurs),
                            "lignes": [[instant_de(l.appel_id).strftime("%H:%M:%S"), l.statut, l.app_id,
                                        l.tokens_entree + l.tokens_sortie, l.latence_ms, l.erreur or ""] for l in erreurs[:12]]}
    print(f"  historique : {len(applications)} applications le {hier}, {len(equipes)} équipes en {mois}, "
          f"incident {incident and incident['modele']} le {incident and incident['jour']}")
    return {"jour": hier.isoformat(), "mois": mois, "applications": applications, "equipes": equipes, "incident": incident}


# --- catalogue -------------------------------------------------------------------------------------------

def catalogue(ctx) -> dict:
    prix = dict(ctx.r.zrange(ctx.cles.idx_prix(), 0, -1, withscores=True))
    modeles = [{"id": m.modele_id, "nom": m.nom, "fournisseur": m.fournisseur_id, "statut": m.statut,
                "taches": sorted(m.taches), "contexte": m.fenetre_contexte, "qualite": m.qualite,
                "prix_entree": _f(m.tarif.prix_entree), "prix_sortie": _f(m.tarif.prix_sortie),
                "prix_mixte": round(prix.get(m.modele_id, float(m.prix_mixte)), 4)}
               for m in sorted(catalogue_c.tous_les_modeles(ctx.db), key=lambda m: m.modele_id)]
    jours = [(maintenant().date() - timedelta(days=i)).isoformat() for i in range(7)]
    palmares = {nom: [[membre, score] for membre, score in classements.palmares(ctx.r, ctx.cles, nom, jours, 10)]
                for nom in (classements.MODELES_APPELS, classements.MODELES_COUT, classements.APPS_COUT)}
    print(f"  catalogue : {len(modeles)} modèles, classements sur {jours[-1]} .. {jours[0]}")
    return {"modeles": modeles, "jours": [jours[-1], jours[0]], "palmares": palmares,
            "noms": {"appels": classements.MODELES_APPELS, "cout": classements.MODELES_COUT,
                     "apps": classements.APPS_COUT}}


# --- laboratoire -----------------------------------------------------------------------------------------

def _photo(ctx, appel_id, app_id: str, equipe_id: str, depart: int) -> list[str]:
    ligne = journal.lire_appel(ctx.db, appel_id)
    par_app = journal.lire_appel_de_l_application(ctx.db, app_id, instant_de(appel_id).date(), appel_id)
    return ["présent" if marqueur_de(ctx, appel_id) else "absent", _euros(_engage(ctx, equipe_id) - depart),
            "aucune ligne" if ligne is None else f"statut {ligne.statut}"
            + (f", coût {_euros(ligne.cout)}" if ligne.cout is not None else ""),
            "aucune ligne" if par_app is None else f"statut {par_app.statut}"]


def laboratoire(ctx) -> dict:
    app_id, equipe_id = "assistant-support", "support"
    arrets = []
    for point, description in POINTS_D_ARRET.items():
        depart = _engage(ctx, equipe_id)
        d = Demande(cle_de_demonstration(app_id), f"Comment obtenir un duplicata de facture ? ({point})",
                    modele="aquilon-moyen", temperature=0.7, tokens_contexte=900, sortie_max=250)
        try:
            rep = Passerelle(ctx).traiter(d, point)
        except ArretSimule as erreur:
            rep = erreur.reponse
        avant = _photo(ctx, rep.appel_id, app_id, equipe_id, depart)
        debut = time.perf_counter()
        actions = synchronisation.reprendre_les_appels_interrompus(ctx)
        duree = (time.perf_counter() - debut) * 1000
        apres = _photo(ctx, rep.appel_id, app_id, equipe_id, depart)
        ecarts = synchronisation.verifier(ctx)
        arrets.append({"point": point, "description": description, "appel_id": str(rep.appel_id),
                       "panneau": panneau.svg(panneau.depuis_reponse(rep, point)),
                       "avant": avant, "apres": apres, "actions": [a.split(" : ", 1)[-1] for a in actions],
                       "duree_ms": round(duree, 1),
                       "ecarts": {k: len(v) for k, v in ecarts.items()}})
        print(f"  laboratoire : arrêt {point}, {len(actions)} action(s) de reprise")

    n = 8
    cle = preparer_le_laboratoire(ctx)
    m = catalogue_c.lire_modele(ctx.db, "dedale-pro")
    contexte_joint, sortie_max = 3000, 800
    prompts = [f"Analyse la clause n° {i + 1} du contrat et signale les risques." for i in range(n)]
    estimation = max(argent.en_micros(m.cout(compter_tokens(p) + contexte_joint, sortie_max)) for p in prompts)
    aujourd_hui = maintenant().date()
    mois = mois_de(aujourd_hui)
    depense = consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui)
    plafond = depense + int(2.5 * estimation)
    administration.changer_budget(ctx, "labo", argent.en_euros(plafond))
    consultation.reconstruire_budget(ctx, "labo", mois, aujourd_hui)
    passerelle = Passerelle(ctx, FournisseursSimules(ctx, attendre=True, acceleration=8))
    reponses = simultanement(n, lambda i: passerelle.traiter(Demande(
        cle, prompts[i], modele="dedale-pro", tache="raisonnement", temperature=0.7, sortie_max=sortie_max,
        tokens_contexte=contexte_joint)))
    budget = {"plafond": plafond, "depense": depense, "estimation": estimation,
              "engage": controle.lire_budget(ctx.r, ctx.cles, "labo", mois)["engage"],
              "consigne": consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui),
              "en_attente": len([1 for t, _ in controle.appels_en_cours(ctx.r, ctx.cles) if "|labo|" in t]),
              "appels": [{"accepte": r.accepte, "motif": r.motif, "tentatives": r.tentatives_budget,
                          "cout_micros": _micros(r.cout) if r.accepte else None} for r in reponses]}
    print(f"  laboratoire : {sum(r.accepte for r in reponses)} appels servis sur {n}, plafond respecté : "
          f"{budget['engage'] <= plafond}")
    return {"arrets": arrets, "budget": budget}


# --- traces d'agents -------------------------------------------------------------------------------------

def traces_d_agents(ctx, graines=(3, 8, 21)) -> dict:
    passerelle = Passerelle(ctx, FournisseursSimules(ctx, attendre=True))
    executions = []
    for g in graines:
        session_id = demo.executer(ctx, passerelle, cle_de_demonstration(demo.APPLICATION), graine=g)
        spans = traces.lire_spans(ctx, session_id)
        noeuds = traces.a_plat(traces.arbre(spans))
        origine = min(n.span.debut for n in noeuds)
        b = traces.bilan(spans)
        resume = journal.sessions_de_l_application(ctx.db, demo.APPLICATION, instant_de(session_id).date(), 50)
        objet = next((s.objet for s in resume if s.session_id == session_id), "")
        executions.append({
            "heure": instant_de(session_id).strftime("%H:%M:%S"), "objet": objet,
            "bilan": {"spans": b["spans"], "llm": b["llm"], "outils": b["outils"], "erreurs": b["erreurs"],
                      "cout_micros": argent.en_micros(b["cout"]), "duree_ms": b["duree_ms"]},
            "spans": [{"branche": traces.branche(n), "type": n.span.type,
                       "nom": (n.span.modele or n.span.nom) if n.span.type == "llm" else n.span.nom,
                       "acteur": n.span.acteur or "", "debut": round((n.span.debut - origine).total_seconds() * 1000, 1),
                       "duree": n.span.duree_ms, "statut": n.span.statut, "erreur": n.span.erreur or "",
                       "tokens": n.span.tokens, "cout_micros": argent.en_micros(n.span.cout),
                       "documents": n.span.attributs.get("documents"),
                       "entree": n.span.entree or "", "sortie": n.span.sortie or ""} for n in noeuds]})
        print(f"  traces : session {objet}, {b['spans']} spans, {b['erreurs']} échec(s)")
    jour = maintenant().date()
    outils = traces_r.outils_du_jour(ctx.r, ctx.cles, jour.isoformat())
    derniers = {l["outil"]: [[instant_de(x.span_id).strftime("%H:%M:%S"), x.statut, x.duree_ms, x.erreur or ""]
                             for x in traces_c.appels_de_l_outil(ctx.db, l["outil"], jour, 8)] for l in outils}
    return {"application": demo.APPLICATION, "executions": executions,
            "outils": [{**l, "duree_moyenne_ms": round(l["duree_moyenne_ms"], 1)} for l in outils], "derniers": derniers}


# --- vue d'ensemble, charge ------------------------------------------------------------------------------

def bases(ctx) -> dict:
    return {"redis": [[f"{ctx.cles.p}:{f}", t, n] for f, t, n in entretien.inventaire(ctx.r, ctx.cles)],
            "cassandra": [[t["table"], t["partition"], t["clustering"]] for t in schema.decrire(ctx.db, ctx.config)]}


def charge() -> dict | None:
    from aiguilleur.experiences.charge import RESULTATS, lire_mesures
    if not (RESULTATS / "charge_mesures.csv").exists():
        return None
    machine = json.loads((RESULTATS / "charge_machine.json").read_text(encoding="utf-8"))
    return {"machine": {k: machine[k] for k in ("date", "processeur", "coeurs_logiques", "python") if k in machine},
            "mesures": lire_mesures()}


def verifier_publiable(texte: str) -> None:
    for motif_, nature in INTERDITS:
        trouve = motif_.search(texte)
        if trouve:
            raise ValueError(f"le fichier à publier contient une {nature} : {trouve.group(0)[:12]}…")


def enregistrer(fichier: Path = FICHIER) -> Path:
    debut = time.time()
    print(f"banc : keyspace {KEYSPACE}, base Redis {BASE_REDIS}, jeu de données « moyen » (graine 42)")
    ctx = ouvrir_banc("moyen", 42, KEYSPACE, base_redis=BASE_REDIS, prefixe=PREFIXE)
    try:
        print(f"  chargé en {time.time() - debut:.0f} s")
        donnees = {"enregistre_le": maintenant().strftime("%Y-%m-%d %H:%M UTC"),
                   "console": console(ctx), "laboratoire": laboratoire(ctx), "traces": traces_d_agents(ctx),
                   "trafic": trafic(ctx), "historique": historique(ctx), "catalogue": catalogue(ctx)}
        donnees["bases"] = bases(ctx)
        donnees["charge"] = charge()
    finally:
        fermer_banc(ctx)
        print(f"banc supprimé (keyspace {KEYSPACE}, clés {PREFIXE}:* de la base {BASE_REDIS})")
    texte = json.dumps(donnees, ensure_ascii=False, default=str, separators=(",", ":"))
    verifier_publiable(texte)
    fichier.parent.mkdir(parents=True, exist_ok=True)
    fichier.write_text(texte, encoding="utf-8")
    print(f"écrit : {fichier.relative_to(RACINE)} ({len(texte) / 1024:.0f} Kio) en {time.time() - debut:.0f} s ; "
          "aucune clé d'API, aucune adresse, aucun secret")
    return fichier
