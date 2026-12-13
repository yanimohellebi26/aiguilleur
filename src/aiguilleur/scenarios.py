"""Scénarios d'intégration S1 à S11 : chaque scénario fait travailler les deux bases dans la même action.

Un scénario affiche ce qu'il fait, la trace des opérations sur chaque base, puis l'état des deux
bases. Les mêmes fonctions servent à la ligne de commande (`./aiguilleur scenario S4`) et au notebook.
Chaque scénario remet en place ce qu'il a modifié : on peut les rejouer dans n'importe quel ordre.
"""

from __future__ import annotations

import dataclasses
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import redis

from . import affichage as A
from . import argent
from .cassandra_db import catalogue as catalogue_c
from .cassandra_db import comptes, journal
from .connexions import Contexte
from .domaine import Demande, Reponse, instant_de, maintenant, mois_de
from .empreintes import compter_tokens, empreinte_cle
from .redis_db import cache, classements, controle, entretien, sessions
from .redis_db import catalogue as catalogue_r
from .redis_db import fournisseurs as sante
from .services import ArretSimule, administration, consolidation, consultation, synchronisation
from .services.passerelle import POINTS_D_ARRET, Passerelle
from .simulation.fournisseurs import FournisseursSimules
from .simulation.generateur import cle_de_demonstration


# --- outils communs ------------------------------------------------------------------------------

def avec(ctx: Contexte, **durees) -> Contexte:
    """Le même contexte avec des durées raccourcies : une expiration se voit alors en quelques secondes."""
    return dataclasses.replace(ctx, config=ctx.config.avec(**durees))


def reference() -> str:
    """Un suffixe unique : deux exécutions du scénario n'envoient jamais la même requête."""
    return uuid.uuid4().hex[:6]


def euros(micros: int | str | None) -> str:
    return "—" if micros is None else f"{A.cellule(argent.en_euros(micros))} €"


def engage(ctx: Contexte, equipe_id: str) -> int:
    return controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois_de(maintenant())).get("engage", 0)


def marqueur_de(ctx: Contexte, appel_id) -> str | None:
    """Le marqueur d'appel en cours d'un appel donné, s'il existe encore."""
    for texte, _ in controle.appels_en_cours(ctx.r, ctx.cles):
        if texte.startswith(str(appel_id)):
            return texte
    return None


def attendre_le_debut_d_une_fenetre(fenetre: int) -> None:
    reste = fenetre - time.time() % fenetre
    A.note(f"(attente de {reste:.1f} s : la démonstration commence au début d'une fenêtre de {fenetre} s)")
    time.sleep(reste + 0.05)


def simultanement(n: int, fonction) -> list:
    """Lance n exécutions au même instant (une barrière retient les fils jusqu'à ce qu'ils soient tous prêts)."""
    barriere = threading.Barrier(n)

    def partir(i: int):
        barriere.wait()
        return fonction(i)

    with ThreadPoolExecutor(max_workers=n) as groupe:
        return list(groupe.map(partir, range(n)))


def etat_des_bases(ctx: Contexte, rep: Reponse, app_id: str, equipe_id: str, empreinte: str | None = None) -> None:
    """Ce que chaque base contient au sujet d'un appel."""
    db, r, cles, cfg = ctx.db, ctx.r, ctx.cles, ctx.config
    jour, lignes = instant_de(rep.appel_id).date(), []
    l = journal.lire_appel(db, rep.appel_id)
    if l is None:
        lignes.append(["Cassandra", "appels_par_id", "aucune ligne"])
    else:
        reste = journal.duree_restante_du_texte(db, rep.appel_id)
        lignes.append(["Cassandra", "appels_par_id", f"statut {l.statut} · modèle {l.modele_servi or '—'} · "
                       f"{l.tokens_entree or 0} + {l.tokens_sortie or 0} tokens · coût {A.cellule(l.cout)} € · "
                       + (f"texte conservé encore {reste} s" if reste else "pas de texte")])
    par_app = journal.lire_appel_de_l_application(db, app_id, jour, rep.appel_id)
    lignes.append(["Cassandra", "appels_par_application_jour",
                   f"1 ligne dans la partition ({app_id}, {jour}) : statut {par_app.statut}" if par_app else "aucune ligne"])
    if l is not None and (l.modele_servi or l.modele_demande) and par_app:
        modele = l.modele_servi or l.modele_demande
        du_modele = [x for x in journal.appels_du_modele(db, modele, jour, par_app.statut, 200) if x.appel_id == rep.appel_id]
        lignes.append(["Cassandra", "appels_par_modele_jour",
                       f"1 ligne dans la partition ({modele}, {jour})" if du_modele else "aucune ligne"])
    budget = controle.lire_budget(r, cles, equipe_id, mois_de(jour))
    lignes.append(["Redis", cles.budget(equipe_id, mois_de(jour)),
                   f"engagé {euros(budget.get('engage'))} sur {euros(budget.get('plafond'))} · "
                   f"{budget.get('appels', 0)} appel(s) soldé(s)"])
    lignes.append(["Redis", cles.en_cours(), "réservation en attente de solde" if marqueur_de(ctx, rep.appel_id)
                   else "aucun marqueur pour cet appel : la réservation est soldée"])
    if empreinte:
        compte, duree = controle.appels_dans_la_fenetre(r, cles, empreinte, cfg.fenetre_quota)
        lignes.append(["Redis", f"{cles.p}:quota:<clé>:<fenêtre>", f"{compte} appel(s) dans la fenêtre · expire dans {duree} s"])
    recents = classements.recents(r, cles, 1)
    if recents:
        lignes.append(["Redis", cles.recents(), f"en tête : {recents[0]['app_id']} · {recents[0]['modele']} · {recents[0]['statut']}"])
    A.tableau(lignes, ["base", "où", "contenu"], largeurs_max={"où": 31, "contenu": 56})


def envoyer(passerelle: Passerelle, d: Demande, arret: str | None = None) -> Reponse:
    """Envoie une demande ; en cas d'arrêt simulé, renvoie la réponse partielle."""
    try:
        return passerelle.traiter(d, arret)
    except ArretSimule as erreur:
        return erreur.reponse


# --- S1 --------------------------------------------------------------------------------------------

def s1(ctx: Contexte) -> None:
    A.titre("S1. Premier appel : contrôle dans Redis, fournisseur, trace dans Cassandra")
    app, equipe = "assistant-support", "support"
    cle = cle_de_demonstration(app)
    empreinte = empreinte_cle(cle)
    passerelle = Passerelle(ctx)
    controle.oublier_profil(ctx.r, ctx.cles, empreinte)
    A.note("L'application assistant-support (équipe support) appelle le modèle aquilon-moyen. Le profil "
           "de sa clé a été retiré du cache pour montrer un tout premier passage.")
    rep = passerelle.traiter(Demande(cle, f"Comment exporter les factures de l'année ? (réf. {reference()})",
                                     modele="aquilon-moyen", tokens_contexte=800, sortie_max=300))
    A.sous_titre("Trace du premier appel : la base sollicitée, l'opération, sa durée")
    A.trace(rep.trace)
    A.verdict(rep)
    A.sous_titre("État des deux bases après l'appel")
    etat_des_bases(ctx, rep, app, equipe, empreinte)

    rep2 = passerelle.traiter(Demande(cle, f"Comment ajouter un utilisateur à mon compte ? (réf. {reference()})",
                                      modele="aquilon-moyen", tokens_contexte=800, sortie_max=300))
    A.sous_titre("Appel suivant de la même application : le profil vient du cache")
    A.trace(rep2.trace)
    A.verdict(rep2)
    lectures = sum(1 for o in rep.trace if o.base == "Cassandra" and o.operation.startswith("SELECT"))
    A.note(f"Premier appel : {lectures} lecture Cassandra (la clé et son application), puis mise en cache du "
           f"profil pour {ctx.config.ttl_profil} s. Appel suivant : aucune lecture Cassandra ; tous les contrôles "
           "se font dans Redis, et Cassandra ne reçoit que les écritures du journal.")


# --- S2 --------------------------------------------------------------------------------------------

def s2(ctx: Contexte) -> None:
    A.titre("S2. La même requête une seconde fois : réponse servie par le cache")
    app = "sql-copilote"
    cle = cle_de_demonstration(app)
    passerelle = Passerelle(ctx)
    d = Demande(cle, f"Écris une requête SQL qui calcule le chiffre d'affaires par mois. (réf. {reference()})",
                modele="boree-code", tache="code", tokens_contexte=1200, sortie_max=400)
    rep1 = passerelle.traiter(d)
    A.sous_titre("1. Première fois : le fournisseur est sollicité, la réponse est mise en cache")
    A.verdict(rep1)
    rep2 = passerelle.traiter(d)
    A.sous_titre("2. Requête strictement identique : trace du second appel")
    A.trace(rep2.trace)
    A.verdict(rep2)

    A.sous_titre("3. État des deux bases")
    ligne2 = journal.lire_appel(ctx.db, rep2.appel_id)
    empreinte = ligne2.empreinte_requete
    en_cache = cache.lire(ctx.r, ctx.cles, empreinte)
    A.tableau([
        ["Redis", ctx.cles.cache_reponse(empreinte[:10] + "…"), f"STRING JSON de {len(en_cache['texte'])} caractères · expire dans "
         f"{cache.duree_restante(ctx.r, ctx.cles, empreinte)} s · issue de l'appel {en_cache['appel_d_origine'][:8]}…"],
        ["Redis", ctx.cles.cache_generation("boree-code"), f"génération {cache.generation(ctx.r, ctx.cles, 'boree-code')}"],
        ["Cassandra", "appels_par_id (1er appel)", f"statut {journal.lire_appel(ctx.db, rep1.appel_id).statut} · coût {A.cellule(rep1.cout)} €"],
        ["Cassandra", "appels_par_id (2e appel)", f"statut {ligne2.statut} · coût {A.cellule(ligne2.cout)} € · même empreinte de requête"],
    ], ["base", "où", "contenu"], largeurs_max={"où": 34, "contenu": 54})
    A.note("L'appel servi par le cache est consigné (statut « cache », coût nul) : le journal reste complet. "
           "Il compte dans le quota, pas dans le budget.")

    A.sous_titre("4. Ce qui n'est pas réutilisé")
    essais = [("température 0,7 (réponse non déterministe)", dataclasses.replace(d, temperature=0.7)),
              ("sortie_max 500 au lieu de 400", dataclasses.replace(d, sortie_max=500)),
              ("autre modèle (fortuna-code)", dataclasses.replace(d, modele="fortuna-code"))]
    lignes = []
    for libelle, demande in essais:
        rep = passerelle.traiter(demande)
        lignes.append([libelle, rep.verdict, rep.modele_servi, f"{A.cellule(rep.cout)} €"])
    A.tableau(lignes, ["variation de la requête", "verdict", "modèle", "coût"])

    A.sous_titre("5. Invalidation : une nouvelle version du modèle rend ses réponses caduques")
    version = catalogue_c.lire_modele(ctx.db, "boree-code").version
    generation = administration.publier_version(ctx, "boree-code", "2026-12")
    rep3 = passerelle.traiter(d)
    A.tableau([
        ["Cassandra", "UPDATE modeles SET version = '2026-12' WHERE modele_id = 'boree-code'", "référence"],
        ["Redis", f"INCR {ctx.cles.cache_generation('boree-code')}", f"génération {generation}"],
        ["Redis", "ancienne réponse", f"encore présente {cache.duree_restante(ctx.r, ctx.cles, empreinte)} s, plus jamais demandée"],
        ["Passerelle", "même requête rejouée", f"{rep3.verdict} par {rep3.modele_servi} : la génération fait partie de l'empreinte"],
    ], ["base", "opération", "effet"], largeurs_max={"opération": 44, "effet": 38})
    administration.publier_version(ctx, "boree-code", version)
    stats = classements.stats_jour(ctx.r, ctx.cles, maintenant().date().isoformat())
    A.note(f"Compteurs du jour (Redis) : {stats.get('cache', 0)} appel(s) servi(s) par le cache, "
           f"{stats.get('tokens_economises', 0)} tokens et {euros(stats.get('micros_economises', 0))} économisés. "
           f"(La version d'origine {version} est rétablie.)")


# --- S3 --------------------------------------------------------------------------------------------

def s3(ctx: Contexte) -> None:
    A.titre("S3. Rafale d'appels au-delà du quota d'une clé")
    fenetre = 10
    court = avec(ctx, fenetre_quota=fenetre)
    app = "prototype-vocal"
    cle = cle_de_demonstration(app)
    empreinte = empreinte_cle(cle)
    passerelle = Passerelle(court)
    quota = comptes.lire_application(ctx.db, app).quota_par_minute
    envois = quota + 10
    A.note(f"L'application {app} a droit à {quota} appels par fenêtre. Huit clients envoient {envois} appels "
           f"en même temps. Pour la démonstration la fenêtre dure {fenetre} s (60 s en configuration normale).")
    passerelle.traiter(Demande(cle, "Bonjour", modele="aquilon-petit", temperature=0.7))     # met le profil en cache
    attendre_le_debut_d_une_fenetre(fenetre)
    jour = maintenant().date()
    consignes_avant = journal.compter_appels(ctx.db, app, jour)
    debut = time.perf_counter()
    with ThreadPoolExecutor(max_workers=8) as groupe:
        reponses = list(groupe.map(lambda i: passerelle.traiter(Demande(
            cle, f"Question n° {i} (réf. {reference()})", modele="aquilon-petit", temperature=0.7, sortie_max=60)), range(envois)))
    duree = time.perf_counter() - debut
    verdicts = Counter((rep.verdict, rep.motif) for rep in reponses)
    consignes = journal.compter_appels(ctx.db, app, jour) - consignes_avant
    compte, vie = controle.appels_dans_la_fenetre(court.r, court.cles, empreinte, fenetre)

    A.sous_titre(f"1. Résultat de la rafale ({envois} appels en {duree:.2f} s)")
    A.tableau([[verdict, motif or "—", n] for (verdict, motif), n in sorted(verdicts.items())], ["verdict", "motif", "appels"])
    A.sous_titre("2. État des deux bases")
    stats = classements.stats_heure(ctx.r, ctx.cles, maintenant().strftime("%Y%m%d%H"))
    A.tableau([
        ["Redis", f"{ctx.cles.p}:quota:<clé>:<fenêtre>", f"compteur à {compte} : INCR compte aussi les appels refusés · expire dans {vie} s"],
        ["Redis", f"{ctx.cles.p}:stats:heure:<heure>", f"refus_quota_depasse = {stats.get('refus_quota_depasse', 0)} depuis le début de l'heure"],
        ["Cassandra", "appels_par_application_jour", f"{consignes} lignes ajoutées : seuls les appels acceptés sont consignés"],
    ], ["base", "où", "contenu"], largeurs_max={"où": 31, "contenu": 56})
    refuse = next(rep for rep in reponses if rep.verdict == "refuse")
    A.sous_titre("3. Trace d'un appel refusé : deux lectures Redis, un compteur, rien d'autre")
    A.trace(refuse.trace)
    A.verdict(refuse)

    attendre_le_debut_d_une_fenetre(fenetre)
    rep = passerelle.traiter(Demande(cle, f"Question d'après (réf. {reference()})", modele="aquilon-petit", temperature=0.7, sortie_max=60))
    A.sous_titre("4. Fenêtre suivante : le compteur est une autre clé, il repart de zéro")
    A.verdict(rep)
    A.note(f"Sur {envois} appels simultanés, exactement {quota} ont été servis : INCR est atomique, deux clients "
           "ne peuvent pas lire le même compteur. Aucun appel refusé n'a atteint un fournisseur ni Cassandra.")


# --- S4 --------------------------------------------------------------------------------------------

def preparer_le_laboratoire(ctx: Contexte) -> str:
    """Équipe et application réservées aux essais de budget. Renvoie la clé de l'application."""
    cle = cle_de_demonstration("labo-budget")
    if comptes.lire_equipe(ctx.db, "labo") is None:
        comptes.enregistrer_equipe(ctx.db, "labo", "Laboratoire (essais)", "—", Decimal("1.00"), maintenant())
    if comptes.lire_application(ctx.db, "labo-budget") is None:
        administration.creer_application(ctx, "labo-budget", "labo", "Essais de budget", "lot", 600, {"dedale-pro"},
                                         {"cache": "non", "tache": "raisonnement"}, {"essai"})
    if comptes.lire_cle(ctx.db, empreinte_cle(cle)) is None:
        administration.delivrer_cle(ctx, "labo-budget", "démonstration", cle)
    return cle


def s4(ctx: Contexte) -> None:
    A.titre("S4. Huit appels simultanés sur le reliquat d'un budget")
    cle = preparer_le_laboratoire(ctx)
    m = catalogue_c.lire_modele(ctx.db, "dedale-pro")
    contexte, sortie_max, n = 3000, 800, 8
    prompts = [f"Analyse la clause n° {i + 1} du contrat et signale les risques. (réf. {reference()})" for i in range(n)]
    estimation = max(argent.en_micros(m.cout(compter_tokens(p) + contexte, sortie_max)) for p in prompts)
    aujourd_hui = maintenant().date()
    mois = mois_de(aujourd_hui)
    depense = consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui)
    plafond = depense + int(2.5 * estimation)
    administration.changer_budget(ctx, "labo", argent.en_euros(plafond))          # Cassandra, puis Redis
    consultation.reconstruire_budget(ctx, "labo", mois, aujourd_hui)

    A.sous_titre("1. Situation de départ : le reliquat couvre deux appels, pas trois")
    A.tableau([
        ["plafond du mois (Cassandra, table equipes)", euros(plafond)],
        ["déjà engagé (Redis, HASH du budget)", euros(depense)],
        ["reliquat", euros(plafond - depense)],
        ["coût maximal d'un appel (réservé avant l'appel)", euros(estimation)],
    ], ["donnée", "montant"])

    passerelle = Passerelle(ctx, FournisseursSimules(ctx, attendre=True, acceleration=8))
    reponses = simultanement(n, lambda i: passerelle.traiter(Demande(
        cle, prompts[i], modele="dedale-pro", tache="raisonnement", temperature=0.7, sortie_max=sortie_max,
        tokens_contexte=contexte)))
    A.sous_titre(f"2. {n} appels lancés au même instant")
    A.tableau([[i + 1, rep.verdict, rep.motif or "—", rep.tentatives_budget, f"{A.cellule(rep.cout)} €" if rep.accepte else "—"]
               for i, rep in enumerate(reponses)],
              ["appel", "verdict", "motif", "tentatives WATCH/EXEC", "coût réel"])
    servis = [rep for rep in reponses if rep.verdict == "servi"]
    budget = controle.lire_budget(ctx.r, ctx.cles, "labo", mois)
    consigne = consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui)

    A.sous_titre("3. Après coup : la règle est-elle respectée ?")
    A.tableau([
        ["Redis", "engagé au plus fort (2 réservations)", euros(depense + len(servis) * estimation), "≤ plafond" if depense + len(servis) * estimation <= plafond else "DÉPASSEMENT"],
        ["Redis", "engagé après le solde des appels", euros(budget["engage"]), "≤ plafond" if budget["engage"] <= plafond else "DÉPASSEMENT"],
        ["Cassandra", "dépense consignée dans le journal", euros(consigne), "= Redis" if consigne == budget["engage"] else "≠ Redis"],
        ["Redis", "réservations en attente", len([1 for t, _ in controle.appels_en_cours(ctx.r, ctx.cles) if "|labo|" in t]), "aucune"],
    ], ["base", "donnée", "valeur", "contrôle"])
    A.sous_titre("4. Trace de la réservation d'un appel servi, puis d'un appel refusé")
    refuse = next(rep for rep in reponses if rep.verdict == "refuse")
    A.trace([o for o in servis[0].trace if "WATCH" in o.operation or "MULTI ; HINCRBY budget" in o.operation])
    A.trace([o for o in refuse.trace if "WATCH" in o.operation or "refus" in o.operation])
    A.note(f"{len(servis)} appels servis sur {n}, et le montant engagé n'a jamais dépassé le plafond. Le coût "
           "réel étant inférieur au coût réservé, le solde rend la différence : il reste du budget après coup.")

    A.sous_titre("5. Le mécanisme au ralenti : deux clients dont on force l'entrelacement")
    cle_budget, montant = ctx.cles.budget("labo", mois), 2000
    etapes = []
    with ctx.r.pipeline() as a:
        a.watch(cle_budget)
        lu = int(a.hmget(cle_budget, "engage")[0])
        etapes.append(["client A", "WATCH budget ; HMGET engage", f"lit {euros(lu)}"])
        id_b = uuid.uuid1()
        b = controle.reserver(ctx.r, ctx.cles, "labo", mois, montant, id_b)
        etapes.append(["client B", "WATCH ; HMGET ; MULTI ; HINCRBY ; EXEC", f"réserve {euros(montant)} → engagé {euros(b.engage)}"])
        a.multi()
        a.hincrby(cle_budget, "engage", montant)
        try:
            a.execute()
            issue = "EXEC a abouti"
        except redis.WatchError:
            issue = "EXEC annulé : la clé surveillée a changé depuis la lecture"
        etapes.append(["client A", "MULTI ; HINCRBY engage ; EXEC", issue])
    apres = controle.lire_budget(ctx.r, ctx.cles, "labo", mois)["engage"]
    etapes.append(["client A", "nouvelle tentative : WATCH ; HMGET engage", f"lit {euros(apres)}, la valeur à jour, et décide sur elle"])
    A.tableau(etapes, ["qui", "commandes", "résultat"], largeurs_max={"résultat": 44})
    controle.liberer(ctx.r, ctx.cles, "labo", mois, montant, id_b)
    A.note("Sans WATCH, le client A aurait ajouté son montant à une valeur périmée : deux clients auraient pu "
           "dépasser le plafond ensemble. La colonne « tentatives » du tableau 2 compte ces nouvelles tentatives ; "
           "avec huit clients elles restent rares, l'expérience de concurrence les provoque en nombre.")


# --- S5 --------------------------------------------------------------------------------------------

def s5(ctx: Contexte) -> None:
    A.titre("S5. Session d'agents : un débat de 12 commissaires en 3 tours (36 appels)")
    app = "hemicycle"
    cle = cle_de_demonstration(app)
    passerelle = Passerelle(ctx)
    question = "Faut-il généraliser la semaine de quatre jours ?"
    session_id = passerelle.ouvrir_session(cle, f"Débat : {question}")
    modeles = ["aquilon-grand", "boree-ultra", "dedale-pro", "ceres-pro"]
    reponses = []
    debut = time.perf_counter()
    for tour in range(1, 4):
        for c in range(1, 13):
            acteur = f"commissaire-{c:02d}"
            reponses.append(passerelle.traiter(Demande(
                cle, f"Tour {tour} — {acteur}, donne ta position sur : {question}", modele=modeles[c % 4],
                tache="raisonnement", temperature=0.7, sortie_max=500, session_id=session_id, acteur=acteur,
                tokens_contexte=1200 + 250 * len(reponses))))
    duree = time.perf_counter() - debut
    A.note(f"Session {session_id} ouverte pour l'application {app}, puis 36 appels : "
           f"{Counter(rep.verdict for rep in reponses)['servi']} servis en {duree:.2f} s "
           f"(temps réel de la passerelle et des deux bases ; la durée des modèles est simulée).")

    A.sous_titre("1. Redis : l'état vivant de la session")
    etat = sessions.lire(ctx.r, ctx.cles, session_id)
    echanges = sessions.echanges(ctx.r, ctx.cles, session_id)
    A.tableau([
        ["HASH", ctx.cles.session("<id>"), f"etapes {etat['etapes']} · tokens {etat['tokens']} · coût {euros(etat['cout_micros'])} · "
         f"expire dans {sessions.duree_restante(ctx.r, ctx.cles, session_id)} s (repoussé à chaque étape)"],
        ["LIST", ctx.cles.session_messages("<id>"), f"{len(echanges)} échanges gardés sur 36 (LPUSH + LTRIM) ; en tête : « {echanges[0][:44]}… »"],
        ["ZSET", ctx.cles.sessions_actives(), f"{len(sessions.actives(ctx.r, ctx.cles, ctx.config.ttl_session))} session(s) active(s), triées par dernière activité"],
    ], ["type", "clé", "contenu"], largeurs_max={"contenu": 58})

    A.sous_titre("2. Cassandra : les étapes dans l'ordre (partition de la session, triée par appel_id)")
    etapes = journal.etapes_de_la_session(ctx.db, session_id)
    A.tableau([[e.etape, instant_de(e.appel_id).strftime("%H:%M:%S.%f")[:-3], e.acteur, e.modele_servi, e.statut,
                e.tokens_entree + e.tokens_sortie, f"{A.cellule(e.cout)} €"] for e in etapes[:4] + etapes[-2:]],
              ["étape", "instant", "acteur", "modèle", "statut", "tokens", "coût"])
    A.note(f"(6 lignes affichées sur {len(etapes)} ; elles sortent triées sans ORDER BY, par l'ordre de clustering.)")
    resume = next(s for s in journal.sessions_de_l_application(ctx.db, app, instant_de(session_id).date(), 50)
                  if s.session_id == session_id)
    total = sum(e.cout for e in etapes)
    A.sous_titre("3. Les deux bases disent-elles la même chose ?")
    A.tableau([
        ["Redis", "HASH de la session", etat["etapes"], etat["tokens"], euros(etat["cout_micros"])],
        ["Cassandra", "sessions_par_application_jour (résumé)", resume.etapes, resume.tokens, f"{A.cellule(resume.cout)} €"],
        ["Cassandra", "appels_par_session (somme des 36 lignes)", len(etapes), sum(e.tokens_entree + e.tokens_sortie for e in etapes), f"{A.cellule(total)} €"],
    ], ["base", "source", "étapes", "tokens", "coût"])

    A.sous_titre("4. Fin de session : fermeture explicite, puis nouvel appel")
    sessions.fermer(ctx.r, ctx.cles, session_id)
    rep = passerelle.traiter(Demande(cle, "Une dernière remarque ?", modele="aquilon-grand", tache="raisonnement",
                                     temperature=0.7, session_id=session_id))
    A.verdict(rep)
    A.note(f"La session n'existe plus dans Redis ; ses {len(journal.etapes_de_la_session(ctx.db, session_id))} étapes "
           "restent lisibles dans Cassandra.")

    A.sous_titre("5. Une session abandonnée se ferme seule (durée de vie de 3 s pour la démonstration)")
    court = avec(ctx, ttl_session=3)
    passerelle_courte = Passerelle(court)
    abandonnee = passerelle_courte.ouvrir_session(cle, "session abandonnée")
    passerelle_courte.traiter(Demande(cle, "Première étape", modele="ceres-pro", tache="raisonnement", temperature=0.7,
                                      sortie_max=50, session_id=abandonnee))
    avant = sessions.duree_restante(ctx.r, ctx.cles, abandonnee)
    time.sleep(3.6)
    rep = passerelle_courte.traiter(Demande(cle, "Deuxième étape, trop tard", modele="ceres-pro", tache="raisonnement",
                                            temperature=0.7, session_id=abandonnee))
    actives = [s for s, _ in sessions.actives(court.r, court.cles, 3)]
    A.tableau([
        ["juste après la première étape", f"TTL {avant} s", "session ouverte"],
        ["3,6 s plus tard, sans activité", f"TTL {sessions.duree_restante(ctx.r, ctx.cles, abandonnee)} (clé absente)", f"appel {rep.verdict} : {rep.motif}"],
        ["liste des sessions actives", "ZREMRANGEBYSCORE (ménage par score)", "absente" if str(abandonnee) not in actives else "présente"],
    ], ["moment", "Redis", "conséquence"])


# --- S6 --------------------------------------------------------------------------------------------

def _tarif_dans_les_deux_bases(ctx: Contexte, modele_id: str, tache: str) -> list[list]:
    m = catalogue_c.lire_modele(ctx.db, modele_id)
    copie = next(x for x in catalogue_c.modeles_du_fournisseur(ctx.db, m.fournisseur_id) if x.modele_id == modele_id)
    fiche = catalogue_r.lire_fiche(ctx.r, ctx.cles, modele_id)
    _, depuis = catalogue_c.date_du_tarif(ctx.db, modele_id)
    fr = argent.fr
    return [
        ["Cassandra", "modeles.tarif", f"{fr(m.tarif.prix_entree)} / {fr(m.tarif.prix_sortie)} € (writetime : {depuis:%H:%M:%S})"],
        ["Cassandra", "modeles_par_fournisseur.tarif", f"{fr(copie.tarif.prix_entree)} / {fr(copie.tarif.prix_sortie)} €"],
        ["Redis", f"HASH {ctx.cles.modele(modele_id)}", f"{fr(fiche['prix_entree'])} / {fr(fiche['prix_sortie'])} € · prix mixte {fr(fiche['prix_mixte'])}"],
        ["Redis", "ZSET …:idx:modeles:prix", f"score {fr(ctx.r.zscore(ctx.cles.idx_prix(), modele_id))}"],
        ["Redis", f"ZSET …:idx:modeles:actifs:{tache}:prix", f"score {fr(ctx.r.zscore(ctx.cles.idx_combine(tache), modele_id))}"],
    ]


def s6(ctx: Contexte) -> None:
    A.titre("S6. L'administrateur change un tarif, puis désactive un modèle")
    app, modele_id, tache = "veille-scientifique", "ceres-flash", "resume"
    cle = cle_de_demonstration(app)
    passerelle = Passerelle(ctx)
    origine = catalogue_c.lire_modele(ctx.db, modele_id).tarif

    def appeler(modele: str | None = modele_id) -> Reponse:
        return passerelle.traiter(Demande(cle, f"Résume en cinq points l'article joint. (réf. {reference()})", modele=modele,
                                          tache=tache, tokens_contexte=6000, sortie_max=400))

    A.sous_titre("1. Avant : le tarif de ceres-flash dans les deux bases, et un appel")
    A.tableau(_tarif_dans_les_deux_bases(ctx, modele_id, tache), ["base", "où", "valeur"])
    avant = appeler()
    A.verdict(avant)

    A.sous_titre("2. Changement de tarif : 0,30 / 1,20 € → 0,45 / 1,80 € par million de tokens")
    administration.changer_tarif(ctx, modele_id, Decimal("0.45"), Decimal("1.80"))
    A.requete("Cassandra", "UPDATE modeles USING TIMESTAMP ? SET tarif = ? WHERE modele_id = ?   (+ la copie)")
    A.requete("Redis", "WATCH fiche ; MULTI ; HSET fiche … ; ZADD …:prix … ; ZADD …:actifs:<tâche>:prix … ; EXEC")
    A.tableau(_tarif_dans_les_deux_bases(ctx, modele_id, tache), ["base", "où", "valeur"])
    apres = appeler()
    A.verdict(apres)
    ancien = journal.lire_appel(ctx.db, avant.appel_id)
    A.note(f"L'appel d'avant le changement garde son coût dans le journal ({A.cellule(ancien.cout)} €) : le coût est "
           f"calculé et écrit au moment de l'appel, pas recalculé à la lecture. Le nouvel appel est "
           f"facturé au nouveau tarif ({A.cellule(apres.cout)} € pour {apres.tokens_entree} + {apres.tokens_sortie} tokens).")

    A.sous_titre("3. Le même changement, interrompu entre les deux bases")
    try:
        administration.changer_tarif(ctx, modele_id, Decimal("0.60"), Decimal("2.40"), arret_entre_les_bases=True)
    except ArretSimule as arret:
        A.note(str(arret))
    A.tableau(_tarif_dans_les_deux_bases(ctx, modele_id, tache), ["base", "où", "valeur"])
    perime = appeler()
    attendu = catalogue_c.lire_modele(ctx.db, modele_id).cout(perime.tokens_entree, perime.tokens_sortie)
    A.note(f"Conséquence : la passerelle lit la fiche Redis, donc l'ancien tarif. Un appel est facturé "
           f"{A.cellule(perime.cout)} € au lieu de {A.cellule(attendu)} €. Cassandra a raison, Redis est en retard.")
    A.sous_titre("   Détection, puis réparation")
    for ecart in synchronisation.verifier_catalogue(ctx):
        print(f"  écart : {ecart}")
    rapport = synchronisation.reconcilier(ctx)
    A.note(f"Réconciliation : {len(rapport['catalogue'])} écart(s) corrigé(s) en reconstruisant fiches et index "
           f"depuis Cassandra ; écarts restants : {len(synchronisation.verifier_catalogue(ctx))}.")
    administration.changer_tarif(ctx, modele_id, origine.prix_entree, origine.prix_sortie)

    A.sous_titre("4. Désactivation d'un modèle : le routage et les replis changent")
    automatique = appeler(None)
    administration.changer_statut(ctx, "eole-70", "inactif")
    automatique_apres = appeler(None)
    explicite = appeler("eole-70")
    indisponibles = catalogue_r.autorises_indisponibles(ctx.r, ctx.cles, app)
    A.tableau([
        ["avant", "aucun modèle demandé (tâche résumé)", automatique.modele_servi, "le moins cher des modèles autorisés et actifs"],
        ["eole-70 désactivé", "aucun modèle demandé", automatique_apres.modele_servi, "eole-70 a quitté l'index des actifs"],
        ["eole-70 désactivé", "eole-70 demandé", explicite.modele_servi, "essais : " + " → ".join(explicite.essais)],
        ["eole-70 désactivé", "SDIFF (modèles autorisés) (modèles actifs)", ", ".join(sorted(indisponibles)), "autorisés mais indisponibles"],
    ], ["moment", "demande", "résultat", "explication"], largeurs_max={"demande": 30, "explication": 34})
    administration.changer_statut(ctx, "eole-70", "actif")
    A.note("(Le tarif d'origine de ceres-flash et le statut actif d'eole-70 sont rétablis.)")


# --- S7 --------------------------------------------------------------------------------------------

def s7(ctx: Contexte) -> None:
    A.titre("S7. Révocation d'une clé en cours d'utilisation")
    app = "tri-tickets"
    duree = 6
    court = avec(ctx, ttl_profil=duree)
    passerelle = Passerelle(court)

    def appeler(cle: str) -> Reponse:
        return passerelle.traiter(Demande(cle, f"Classe le message « Je n'arrive plus à me connecter ». (réf. {reference()})",
                                          modele="ceres-nano", tache="extraction", tokens_contexte=300, sortie_max=60))

    def etat(cle: str) -> list:
        empreinte = empreinte_cle(cle)
        profil = controle.lire_profil(ctx.r, ctx.cles, empreinte)
        return [comptes.lire_cle(ctx.db, empreinte).statut,
                f"{profil['statut']}, expire dans {controle.duree_restante_du_profil(ctx.r, ctx.cles, empreinte)} s"
                if profil else "absent du cache"]

    A.note(f"Une clé est délivrée à l'application {app}, utilisée, puis révoquée. Le profil en cache vit {duree} s "
           "pour la démonstration (300 s en configuration normale).")
    cle = administration.delivrer_cle(ctx, app, "démonstration S7")
    lignes = []
    rep = appeler(cle)
    lignes.append(["clé délivrée, premier appel", f"{rep.verdict}", *etat(cle)])
    administration.revoquer_cle(ctx, cle)
    lignes.append(["révocation (Cassandra, puis DEL du profil)", "—", *etat(cle)])
    refus = appeler(cle)
    lignes.append(["appel suivant", f"{refus.verdict} : {refus.motif}", *etat(cle)])
    refus2 = appeler(cle)
    lignes.append(["encore un appel", f"{refus2.verdict} : {refus2.motif}", *etat(cle)])
    A.sous_titre("1. Révocation complète : la clé est refusée dès l'appel suivant")
    A.tableau(lignes, ["étape", "verdict de l'appel", "Cassandra cles_api", "Redis profil en cache"], largeurs_max={"étape": 28})
    A.sous_titre("   Trace du premier refus : le cache est vide, la référence est relue")
    A.trace(refus.trace)
    A.note("Le refus suivant ne lit plus Cassandra : le profil « revoquee » est lui-même en cache.")

    A.sous_titre("2. Révocation interrompue entre les deux bases")
    cle2 = administration.delivrer_cle(ctx, app, "démonstration S7 bis")
    lignes = []
    rep = appeler(cle2)
    lignes.append(["clé délivrée, premier appel", rep.verdict, *etat(cle2)])
    try:
        administration.revoquer_cle(ctx, cle2, arret_entre_les_bases=True)
    except ArretSimule as arret:
        A.note(str(arret))
    rep = appeler(cle2)
    lignes.append(["révoquée dans Cassandra seulement", f"{rep.verdict} ← clé révoquée, encore acceptée", *etat(cle2)])
    reste = controle.duree_restante_du_profil(ctx.r, ctx.cles, empreinte_cle(cle2))
    time.sleep(max(0, reste) + 1.2)
    rep = appeler(cle2)
    lignes.append([f"{reste + 1} s plus tard : le profil a expiré", f"{rep.verdict} : {rep.motif}", *etat(cle2)])
    A.tableau(lignes, ["étape", "verdict de l'appel", "Cassandra cles_api", "Redis profil en cache"],
              largeurs_max={"étape": 27, "verdict de l'appel": 22})
    A.note(f"Si la suppression du profil dans Redis n'a pas lieu, la clé révoquée reste acceptée, mais au plus "
           f"pendant la durée de vie du profil en cache ({duree} s ici). Cette durée de vie est la borne de l'écart : "
           "c'est elle qu'on règle selon le risque accepté.")
    administration.supprimer_cle(ctx, cle)
    administration.supprimer_cle(ctx, cle2)


# --- S8 --------------------------------------------------------------------------------------------

def s8(ctx: Contexte) -> None:
    A.titre("S8. Panne du fournisseur principal : repli, puis suspension")
    suspension = 6
    court = avec(ctx, duree_suspension=suspension)
    app = "assistant-support"
    cle = cle_de_demonstration(app)
    passerelle = Passerelle(court)
    r, cles = ctx.r, ctx.cles
    for f in ("aquilon", "ceres"):
        sante.lever_suspension(r, cles, f)
        sante.reparer(r, cles, f)

    def appeler() -> Reponse:
        return passerelle.traiter(Demande(cle, f"Comment modifier mon moyen de paiement ? (réf. {reference()})",
                                          modele="aquilon-moyen", temperature=0.7, tokens_contexte=700, sortie_max=200))

    def sante_de(f: str) -> str:
        e = sante.etat(r, cles, [f])[f]
        return f"{e['echecs']} échec(s)" + (f" · suspendu {e['suspendu']} s" if e["suspendu"] else "")

    A.note(f"Le fournisseur aquilon tombe en panne. L'application demande aquilon-moyen ; son modèle de repli "
           f"autorisé est ceres-flash. Seuil de suspension : {court.config.seuil_echecs} échecs ; suspension de "
           f"{suspension} s pour la démonstration.")
    sante.declarer_panne(r, cles, "aquilon", 120)
    lignes = []
    for i in range(1, 5):
        rep = appeler()
        lignes.append([f"appel {i}", rep.verdict, rep.modele_servi, " → ".join(rep.essais), sante_de("aquilon")])
    quatrieme = rep
    A.sous_titre("1. Quatre appels pendant la panne")
    A.tableau(lignes, ["", "verdict", "servi par", "essais", "Redis : état d'aquilon"], largeurs_max={"essais": 40})
    A.sous_titre("2. Trace du quatrième appel : le fournisseur suspendu n'est plus sollicité")
    A.trace([o for o in quatrieme.trace if o.base == "Fournisseur" or "fournisseur" in o.operation])
    ligne = journal.lire_appel(ctx.db, quatrieme.appel_id)
    A.sous_titre("3. Ce que Cassandra en garde")
    A.fiche([("appels_par_id", f"modele_demande {ligne.modele_demande} · modele_servi {ligne.modele_servi} · statut {ligne.statut}"),
             ("essais (LIST)", list(ligne.essais)), ("coût", f"{A.cellule(ligne.cout)} € (tarif du modèle qui a servi)")])

    A.sous_titre("4. La panne est réparée ; la suspension, elle, court jusqu'à son terme")
    sante.reparer(r, cles, "aquilon")
    rep = appeler()
    lignes = [["panne réparée", rep.modele_servi, " → ".join(rep.essais), sante_de("aquilon")]]
    time.sleep(sante.reste_de_suspension(r, cles, "aquilon") + 1.1)
    rep = appeler()
    lignes.append(["suspension expirée", rep.modele_servi, " → ".join(rep.essais), sante_de("aquilon")])
    A.tableau(lignes, ["moment", "servi par", "essais", "Redis : état d'aquilon"], largeurs_max={"essais": 40})

    A.sous_titre("5. Tous les fournisseurs possibles sont en panne")
    sante.declarer_panne(r, cles, "aquilon", 60)
    sante.declarer_panne(r, cles, "ceres", 60)
    avant = engage(ctx, "support")
    rep = appeler()
    A.verdict(rep)
    ligne = journal.lire_appel(ctx.db, rep.appel_id)
    A.tableau([
        ["Cassandra", "appels_par_id", f"statut {ligne.statut} · coût {A.cellule(ligne.cout)} € · {ligne.erreur}"],
        ["Redis", "budget de l'équipe", f"engagé {euros(avant)} avant, {euros(engage(ctx, 'support'))} après : la réservation est rendue"],
    ], ["base", "où", "contenu"], largeurs_max={"contenu": 62})
    for f in ("aquilon", "ceres"):
        sante.reparer(r, cles, f)
        sante.lever_suspension(r, cles, f)
    A.note("L'appel en erreur est consigné (statut « erreur », coût nul) et son budget réservé est rendu. "
           "(Les pannes simulées et les suspensions sont levées.)")


# --- S9 --------------------------------------------------------------------------------------------

def s9(ctx: Contexte) -> None:
    A.titre("S9. Arrêt brutal de la passerelle au milieu d'un appel")
    app, equipe = "assistant-support", "support"
    cle = cle_de_demonstration(app)
    passerelle = Passerelle(ctx)
    A.note("Un appel écrit dans les deux bases, dans cet ordre : réservation du budget (Redis), intention (Cassandra), "
           "appel du fournisseur, journal (Cassandra), solde (Redis). On arrête la passerelle à chacun des cinq "
           "points intermédiaires, on regarde ce qui reste, puis on lance la réconciliation.")

    def photo(appel_id) -> list[str]:
        ligne = journal.lire_appel(ctx.db, appel_id)
        par_app = journal.lire_appel_de_l_application(ctx.db, app, instant_de(appel_id).date(), appel_id)
        return ["présent" if marqueur_de(ctx, appel_id) else "absent",
                euros(engage(ctx, equipe) - depart),
                "aucune ligne" if ligne is None else f"statut {ligne.statut}" + (f", coût {A.cellule(ligne.cout)} €" if ligne.cout is not None else ""),
                "aucune ligne" if par_app is None else f"statut {par_app.statut}"]

    for numero, (point, description) in enumerate(POINTS_D_ARRET.items(), start=1):
        depart = engage(ctx, equipe)
        rep = envoyer(passerelle, Demande(cle, f"Comment obtenir un duplicata de facture ? (réf. {reference()})",
                                          modele="aquilon-moyen", temperature=0.7, tokens_contexte=900, sortie_max=250), arret=point)
        apres_arret = photo(rep.appel_id)
        actions = synchronisation.reprendre_les_appels_interrompus(ctx)
        apres_reparation = photo(rep.appel_id)
        A.sous_titre(f"{numero}. Arrêt « {point} » : {description}")
        A.tableau([[lieu, a, b] for lieu, a, b in zip(
            ["Redis      marqueur d'appel en cours", "Redis      budget engagé par cet appel",
             "Cassandra  appels_par_id", "Cassandra  appels_par_application_jour"], apres_arret, apres_reparation)],
            ["où", "après l'arrêt", "après la réconciliation"], largeurs_max={"après l'arrêt": 28, "après la réconciliation": 30})
        for action in actions:
            A.note("→ " + action.split(" : ", 1)[1])

    ecarts = synchronisation.verifier(ctx)
    A.sous_titre("Contrôle final")
    A.note(f"Écarts de catalogue : {len(ecarts['catalogue'])} · budgets en désaccord : {len(ecarts['budgets'])} · "
           f"réservations en attente : {len(ecarts['appels_en_cours'])}.")
    A.note("Dans les cinq cas, aucune dépense ne reste sans trace et aucune réservation ne reste bloquée : le "
           "marqueur Redis dit quel appel est en suspens, la ligne Cassandra dit jusqu'où il était allé. Quand "
           "l'issue est inconnue, l'appel est consigné « interrompu » au coût réservé : on préfère compter trop que pas assez.")


# --- S10 -------------------------------------------------------------------------------------------

def s10(ctx: Contexte) -> None:
    A.titre("S10. Redis redémarre à vide : que retrouve-t-on, et à partir de quoi ?")
    app, equipe = "assistant-support", "support"
    cle = cle_de_demonstration(app)
    empreinte = empreinte_cle(cle)
    passerelle = Passerelle(ctx)
    aujourd_hui = maintenant().date()
    # Un peu de vie avant la panne : une session ouverte, une réponse en cache, un compteur de quota.
    session_id = passerelle.ouvrir_session(cle_de_demonstration("agent-onboarding"), "Accueil d'un nouveau client")
    passerelle.traiter(Demande(cle_de_demonstration("agent-onboarding"), "Présente les étapes de l'inscription.",
                               modele="ceres-flash", temperature=0.5, session_id=session_id))
    question = Demande(cle, "Comment faire pour réinitialiser son mot de passe ?", modele="aquilon-moyen", tokens_contexte=700)
    passerelle.traiter(question)
    consolidation.consolider_jour(ctx, aujourd_hui)
    budget_avant = controle.lire_budget(ctx.r, ctx.cles, equipe, mois_de(aujourd_hui))
    avant = entretien.inventaire(ctx.r, ctx.cles)

    A.sous_titre("1. Avant : ce que contient Redis")
    A.tableau([[f"{ctx.cles.p}:{f}", t, n] for f, t, n in avant], ["famille de clés", "type", "clés"])
    supprimees = entretien.vider(ctx.r, ctx.cles)
    A.sous_titre(f"2. Redis est vidé ({supprimees} clés supprimées) ; un appel arrive aussitôt")
    rep = passerelle.traiter(Demande(cle, f"Comment suivre une livraison ? (réf. {reference()})", tache="dialogue", tokens_contexte=700))
    A.trace([o for o in rep.trace if o.base == "Cassandra" or "absent" in o.resultat or "reconstruit" in o.resultat
             or "mis en cache" in o.resultat or "ZINTERSTORE" in o.operation])
    A.verdict(rep)
    A.note("L'appel est servi sans intervention : le profil est relu dans Cassandra (Cache-Aside), le catalogue et "
           "ses index sont reconstruits, le budget du mois est recalculé à partir du journal. Seules les opérations "
           "de reconstruction sont affichées.")

    A.sous_titre("3. Ce qui est perdu pour de bon")
    rep_session = passerelle.traiter(Demande(cle_de_demonstration("agent-onboarding"), "Étape suivante ?", modele="ceres-flash",
                                             temperature=0.5, session_id=session_id))
    rep_cache = passerelle.traiter(question)
    compte, _ = controle.appels_dans_la_fenetre(ctx.r, ctx.cles, empreinte, ctx.config.fenetre_quota)
    A.tableau([
        ["session d'agent en cours", f"appel {rep_session.verdict} ({rep_session.motif})", "l'agent rouvre une session ; ses étapes passées restent dans Cassandra"],
        ["réponses en cache", f"requête déjà vue : {rep_cache.verdict}", "le fournisseur est payé une seconde fois, puis le cache se regarnit"],
        ["compteurs de quota", f"compteur de la fenêtre : {compte}", "une clé peut dépasser son quota pendant une fenêtre au plus"],
        ["suspensions de fournisseurs", "oubliées", "un fournisseur en panne est réessayé, puis suspendu de nouveau"],
        ["compteurs de l'heure, derniers appels", "repartent de zéro", "données d'affichage ; l'historique exact est dans Cassandra"],
    ], ["donnée", "constat", "conséquence"], largeurs_max={"donnée": 24, "constat": 26, "conséquence": 42})

    A.sous_titre("4. Reconstruction complète à partir de Cassandra")
    consolidation.consolider_jour(ctx, aujourd_hui)
    bilan = synchronisation.initialiser_redis(ctx)
    budget_apres = controle.lire_budget(ctx.r, ctx.cles, equipe, mois_de(aujourd_hui))
    depense = consultation.depense_du_mois(ctx, equipe, mois_de(aujourd_hui), aujourd_hui)
    ecarts = synchronisation.verifier(ctx)
    A.tableau([
        ["catalogue", "tables modeles et fournisseurs", f"{bilan['catalogue']} fiches et leurs index"],
        ["budgets du mois", "journal des appels (somme des coûts), table equipes", f"{bilan['budgets']} équipes ; support : {euros(budget_apres['engage'])}"],
        ["classements", "usage_par_equipe_mois (7 derniers jours)", f"{bilan['classements']} jours"],
    ], ["donnée reconstruite", "à partir de", "résultat"], largeurs_max={"à partir de": 40, "résultat": 34})
    A.note(f"Reconstruction en {bilan['secondes']} s. Budget de l'équipe support : {euros(budget_avant.get('engage'))} "
           f"avant la panne, {euros(depense)} recalculés dans Cassandra aujourd'hui (les appels du scénario s'y ajoutent). "
           f"Contrôle : {len(ecarts['catalogue'])} écart de catalogue, {len(ecarts['budgets'])} budget en désaccord.")


# --- S11 -------------------------------------------------------------------------------------------

def s11(ctx: Contexte) -> None:
    A.titre("S11. Effacement des données d'une application")
    app, equipe = "demo-effacement", "produit"
    aujourd_hui = maintenant().date()
    mois = mois_de(aujourd_hui)
    if comptes.lire_application(ctx.db, app) is None:
        administration.creer_application(ctx, app, equipe, "Application à effacer", "assistant", 60,
                                         {"aquilon-petit", "boree-rapide"}, {"cache": "oui"}, {"essai"})
    cle = administration.delivrer_cle(ctx, app, "démonstration S11")
    passerelle = Passerelle(ctx)
    session_id = passerelle.ouvrir_session(cle, "session à effacer")
    reponses = [passerelle.traiter(Demande(cle, f"Question n° {i} (réf. {reference()})", modele="aquilon-petit",
                                           temperature=0.7, sortie_max=80, session_id=session_id if i < 3 else None))
                for i in range(6)]
    consolidation.consolider_jour(ctx, aujourd_hui, [equipe])
    A.note(f"Une application de démonstration ({app}, équipe {equipe}) reçoit une clé, passe 6 appels dont 3 dans "
           "une session, puis demande l'effacement de ses données.")

    def inventaire() -> list:
        empreinte = empreinte_cle(cle)
        application = comptes.lire_application(ctx.db, app)
        return [
            "1 ligne" if application else "aucune",
            "1 ligne" if any(a.app_id == app for a in comptes.applications_de_l_equipe(ctx.db, equipe)) else "aucune",
            "1 ligne" if comptes.lire_cle(ctx.db, empreinte) else "aucune",
            f"{journal.compter_appels(ctx.db, app, aujourd_hui)} lignes",
            f"{sum(1 for rep in reponses if journal.lire_appel(ctx.db, rep.appel_id))} lignes",
            f"{sum(1 for x in journal.appels_du_modele(ctx.db, 'aquilon-petit', aujourd_hui, 'ok', 5000) if x.app_id == app)} lignes",
            f"{len(journal.etapes_de_la_session(ctx.db, session_id))} lignes",
            f"{len(journal.sessions_de_l_application(ctx.db, app, aujourd_hui))} ligne(s)",
            f"{len(journal.usage_de_l_application(ctx.db, equipe, mois, aujourd_hui, app))} ligne(s)",
            "présent" if controle.lire_profil(ctx.r, ctx.cles, empreinte) else "absent",
            "présent" if ctx.r.exists(ctx.cles.app_modeles(app)) else "absent",
            euros(int(ctx.r.zscore(ctx.cles.classement(classements.APPS_COUT, aujourd_hui.isoformat()), app) or 0)),
            euros(engage(ctx, equipe)),
        ]

    lieux = ["Cassandra  applications", "Cassandra  applications_par_equipe", "Cassandra  cles_api",
             "Cassandra  appels_par_application_jour", "Cassandra  appels_par_id", "Cassandra  appels_par_modele_jour",
             "Cassandra  appels_par_session", "Cassandra  sessions_par_application_jour", "Cassandra  usage_par_equipe_mois",
             "Redis      profil de la clé (HASH)", "Redis      modèles autorisés (SET)",
             "Redis      classement des applications (ZSET)", "Redis      budget engagé de l'équipe"]
    avant = inventaire()
    debut, requetes = time.perf_counter(), ctx.db.nb_requetes
    bilan = administration.effacer_application(ctx, app, aujourd_hui, aujourd_hui)
    duree, requetes = time.perf_counter() - debut, ctx.db.nb_requetes - requetes
    A.sous_titre("Les mêmes données, avant et après l'effacement")
    A.tableau([[lieu, a, b] for lieu, a, b in zip(lieux, avant, inventaire())], ["où", "avant", "après"])
    A.note(f"Effacement : {bilan['appels']} appels, {bilan['cles']} clé, en {requetes} requêtes Cassandra et {duree * 1000:.0f} ms. "
           "C'est le prix de la dénormalisation : chaque appel existe en plusieurs copies, et il faut d'abord relire la "
           "partition du jour pour connaître les identifiants à effacer ailleurs. Le budget engagé de l'équipe est "
           "recalculé à partir du journal restant, pour que les deux bases restent d'accord.")


SCENARIOS = {
    "S1": s1, "S2": s2, "S3": s3, "S4": s4, "S5": s5, "S6": s6, "S7": s7, "S8": s8, "S9": s9, "S10": s10, "S11": s11,
}
