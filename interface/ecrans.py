"""Les écrans de l'interface de démonstration (voir app.py) : cinq pour la partie 1, une vue d'ensemble, les
traces d'agents et les essais de charge pour la partie 2.

Aucun écran ne décide rien : chacun appelle les fonctions du paquet aiguilleur, les mêmes que la ligne
de commande et les notebooks, et affiche ce qu'elles renvoient.
"""

from __future__ import annotations

import sys
import threading
import time
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aiguilleur import argent  # noqa: E402
from aiguilleur.cassandra_db import catalogue as catalogue_c  # noqa: E402
from aiguilleur.cassandra_db import comptes, en_date, journal  # noqa: E402
from aiguilleur.connexions import ouvrir  # noqa: E402
from aiguilleur.domaine import TACHES, Demande, instant_de, maintenant, mois_de  # noqa: E402
from aiguilleur.empreintes import compter_tokens  # noqa: E402
from aiguilleur.redis_db import catalogue as catalogue_r  # noqa: E402
from aiguilleur.redis_db import classements, controle, sessions  # noqa: E402
from aiguilleur.redis_db import fournisseurs as sante  # noqa: E402
from aiguilleur.scenarios import marqueur_de, preparer_le_laboratoire, simultanement  # noqa: E402
from aiguilleur.services import ArretSimule, administration, consultation, synchronisation  # noqa: E402
from aiguilleur.services.passerelle import POINTS_D_ARRET, Passerelle  # noqa: E402
from aiguilleur.simulation import trafic as simulateur  # noqa: E402
from aiguilleur.simulation.fournisseurs import FournisseursSimules  # noqa: E402
from aiguilleur.simulation.generateur import APPLICATIONS, cle_de_demonstration  # noqa: E402
from aiguilleur.vitrine import panneau  # noqa: E402

import style as S  # noqa: E402

VERDICTS = {"servi": "servi par un fournisseur", "cache": "servi par le cache", "refuse": "refusé", "erreur": "erreur"}
MOTIFS = {"cle_inconnue": "clé inconnue", "cle_revoquee": "clé révoquée", "modele_non_autorise": "modèle non autorisé",
          "quota_depasse": "quota dépassé", "budget_epuise": "budget épuisé", "session_close": "session close",
          "aucun_modele": "aucun modèle ne convient", "modele_inconnu": "modèle inconnu", "equipe_inconnue": "équipe inconnue"}


# --- connexions et petits outils -------------------------------------------------------------------

@st.cache_resource
def contexte():
    """Une seule connexion à chaque base pour toute l'interface (les deux pilotes sont sûrs entre fils)."""
    return ouvrir()


def euros(montant) -> str:
    """Un montant en euros (Decimal) ou en micro-euros (int), écrit à la française."""
    if montant is None:
        return "—"
    if isinstance(montant, int):
        montant = argent.en_euros(montant)
    return f"{Decimal(montant):.6f} €".replace(".", ",")


def ms(duree: float, decimales: int = 2) -> str:
    return f"{duree:.{decimales}f}".replace(".", ",")


def nombre(valeur, decimales: int = 6) -> str:
    """Un montant sans unité (colonne « coût € ») : 0.000248 → « 0,000248 »."""
    return "" if valeur is None else f"{Decimal(str(valeur)):.{decimales}f}".replace(".", ",")


def motif(code: str | None) -> str:
    return MOTIFS.get(code or "", (code or "—").replace("_", " "))


def tableau(lignes, colonnes, defiler: bool = False):
    """Petit tableau : texte entier, renvoyé à la ligne. Longue liste (defiler) : tableau à défilement, triable."""
    df = pd.DataFrame(lignes, columns=colonnes)
    if defiler:
        st.dataframe(df, hide_index=True, width="stretch", height="content" if len(df) <= 30 else "auto")
    else:
        st.table(df, hide_index=True)


def engage(ctx, equipe_id: str) -> int:
    return controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois_de(maintenant())).get("engage", 0)


def etat_de_l_appel(ctx, appel_id, app_id: str, equipe_id: str) -> tuple[list, list]:
    """Ce que chaque base contient au sujet d'un appel : (lignes Redis, lignes Cassandra)."""
    jour = instant_de(appel_id).date()
    cassandra = []
    ligne = journal.lire_appel(ctx.db, appel_id)
    cassandra.append(["appels_par_id", "aucune ligne" if ligne is None else
                      f"statut {ligne.statut}, {ligne.modele_servi or ligne.modele_demande or '—'}, coût {euros(ligne.cout)}"])
    par_app = journal.lire_appel_de_l_application(ctx.db, app_id, jour, appel_id)
    cassandra.append([f"appels_par_application_jour ({app_id}, {jour})",
                      "aucune ligne" if par_app is None else f"statut {par_app.statut}"])
    budget = controle.lire_budget(ctx.r, ctx.cles, equipe_id, mois_de(jour))
    redis_ = [[ctx.cles.budget(equipe_id, mois_de(jour)), f"engagé {euros(budget.get('engage'))} sur {euros(budget.get('plafond'))}"],
              [ctx.cles.en_cours(), "marqueur présent : réservation non soldée" if marqueur_de(ctx, appel_id) else "aucun marqueur pour cet appel"]]
    return redis_, cassandra


# --- 1. console d'appel ----------------------------------------------------------------------------

def console():
    ctx = contexte()
    S.entete("Console d'appel", "Envoyez une requête au nom d'une application. Le panneau montre la voie qu'elle "
             "suit dans la passerelle, la trace détaille chaque opération sur Redis, Cassandra ou le fournisseur, "
             "avec sa durée.")
    applications = {a["app_id"]: a for a in APPLICATIONS}
    gauche, droite = st.columns([1, 2], gap="large")
    with gauche:
        app_id = st.selectbox("Application", list(applications))
        a = applications[app_id]
        autorises = sorted(comptes.lire_application(ctx.db, app_id).modeles_autorises or ())
        modele = st.selectbox("Modèle", ["le moins cher pour la tâche", *autorises])
        tache = st.selectbox("Tâche", TACHES, index=TACHES.index(a["tache"]))
        temperature = st.slider("Température", 0.0, 1.0, float(a["temperature"]), 0.1, format="%.1f",
                                help="À 0, la réponse peut être reprise du cache.")
        sortie_max = st.number_input("Sortie maximale (tokens)", 16, 4096, int(a["sortie_max"]), 16)
        contexte_joint = st.number_input("Tokens de contexte joints", 0, 100_000, 0, 500)
        arret = st.selectbox("Arrêt simulé de la passerelle", ["aucun", *POINTS_D_ARRET],
                             help="Arrête le traitement à ce point, comme une panne ; voir aussi l'écran Laboratoire.")
    with droite:
        prompt = st.text_area("Requête", "Comment réinitialiser mon mot de passe ?", height=100, key="requete")
        if st.button("Envoyer", type="primary"):
            d = Demande(cle_de_demonstration(app_id), prompt, modele=None if modele.startswith("le moins") else modele,
                        tache=tache, temperature=temperature, sortie_max=int(sortie_max), tokens_contexte=int(contexte_joint))
            try:
                rep, message = Passerelle(ctx).traiter(d, None if arret == "aucun" else arret), ""
            except ArretSimule as erreur:
                rep, message = erreur.reponse, str(erreur)
            st.session_state["console"] = (rep, message, app_id, a["equipe_id"], None if arret == "aucun" else arret)

        if "console" not in st.session_state:
            st.info("Choisissez une application et envoyez une requête.")
            return
        rep, message, app_id, equipe_id, arret_demande = st.session_state["console"]
        if message:
            st.warning(f"{message.capitalize()}. Les réservations en suspens se règlent dans l'écran Laboratoire "
                       "ou par `./aiguilleur reconcilier`.")
        elif rep.verdict == "refuse":
            st.error(f"Refusé : {motif(rep.motif)}. Aucun fournisseur sollicité, rien dans le journal.")
        elif rep.verdict == "erreur":
            st.error(f"Erreur : aucun fournisseur n'a répondu ({', '.join(rep.essais)}).")
        else:
            st.success(f"{VERDICTS[rep.verdict].capitalize()} : {rep.modele_servi} ({rep.fournisseur_id}).")
        c = st.columns(3)
        c[0].metric("Tokens (entrée + sortie)", f"{rep.tokens_entree} + {rep.tokens_sortie}")
        c[1].metric("Coût", "—" if rep.cout is None else f"{argent.en_micros(rep.cout)} µ€", help="1 µ€ = 0,000001 €")
        c[2].metric("Passerelle et bases", f"{ms(rep.passerelle_ms, 1)} ms",
                    help="Temps passé dans la passerelle et les deux bases, sans l'attente du fournisseur.")
        c = st.columns(3)
        c[0].metric("Quota restant (minute)", "—" if rep.quota_restant is None else rep.quota_restant)
        c[1].metric("Budget restant (mois)", "—" if rep.budget_restant is None else argent.afficher_euros(rep.budget_restant, 2))
        c[2].metric("Fournisseur (simulé)", f"{rep.latence_ms} ms" if rep.latence_ms else "—",
                    help="Durée simulée chez le fournisseur, hors temps de la passerelle.")
    S.dessin(panneau.svg(panneau.depuis_reponse(rep, arret_demande)))
    st.subheader("Trace", anchor=False)
    st.table(S.tableau_par_base(pd.DataFrame(
        [[i, o.base, o.operation, o.resultat, ms(o.duree_ms)] for i, o in enumerate(rep.trace, start=1)],
        columns=["n°", "base", "opération", "résultat", "ms"])))
    if rep.appel_id:
        st.subheader("Ce que contient chaque base pour cet appel", anchor=False)
        redis_, cassandra = etat_de_l_appel(ctx, rep.appel_id, app_id, equipe_id)
        g, d = st.columns(2)
        with g:
            st.markdown("**Redis**")
            tableau(redis_, ["clé", "contenu"])
        with d:
            st.markdown("**Cassandra**")
            tableau(cassandra, ["table", "contenu"])
    if rep.texte:
        with st.expander("Texte de la réponse (simulé)"):
            st.write(rep.texte)


# --- 2. trafic en direct ---------------------------------------------------------------------------

@st.cache_resource
def trafic_en_cours() -> dict:
    return {"fil": None, "bilan": None, "erreur": None, "demande": None}


def lancer_le_trafic(appels: int, fils: int) -> None:
    etat, ctx = trafic_en_cours(), contexte()

    def travail():
        try:
            etat["bilan"] = simulateur.lancer(ctx, appels, fils, attendre=True, acceleration=5)
        except Exception as erreur:          # affiché dans l'écran plutôt que perdu dans le fil
            etat["erreur"] = str(erreur)

    etat.update(bilan=None, erreur=None, demande=(appels, fils))
    etat["fil"] = threading.Thread(target=travail, daemon=True)
    etat["fil"].start()


@st.fragment(run_every=2)
def panneau_en_direct():
    ctx = contexte()
    etat = trafic_en_cours()
    if etat["fil"] is not None and etat["fil"].is_alive():
        st.info(f"Trafic en cours : {etat['demande'][0]} appels, {etat['demande'][1]} clients simultanés…")
    elif etat["bilan"]:
        b = etat["bilan"]
        verdicts = ", ".join(f"{n} {v}" for v, n in b["verdicts"].items()) if isinstance(b["verdicts"], dict) else b["verdicts"]
        st.success(f"Dernier lot : {b['appels']} appels en {b['secondes']} s. Temps dans la passerelle : "
                   f"{b['passerelle_ms_mediane']} ms en médiane, {b['passerelle_ms_p95']} ms au 95e centile. "
                   f"Verdicts : {verdicts}.")
    elif etat["erreur"]:
        st.error(etat["erreur"])

    jour = maintenant().date().isoformat()
    s = classements.stats_jour(ctx.r, ctx.cles, jour)
    releves = st.session_state.setdefault("trafic_releves", [])
    releves.append({"t": time.time(), **{k: int(s.get(k, 0)) for k in ("ok", "cache", "refus", "erreurs")}})
    del releves[:-90]                                       # trois minutes de relevés
    c = st.columns(6)
    for colonne, (libelle, champ) in zip(c, [("Appels du jour", "appels"), ("Servis", "ok"), ("Par le cache", "cache"),
                                             ("Refusés", "refus"), ("Erreurs", "erreurs"), ("Interrompus", "interrompus")]):
        colonne.metric(libelle, s.get(champ, 0))
    st.caption(f"Compteurs lus dans le HASH {ctx.cles.stats_jour(jour)}. Tokens épargnés par le cache : "
               f"{s.get('tokens_economises', 0)} ; dépense évitée : {euros(s.get('micros_economises', 0))}.")
    if len(releves) >= 2:
        S.graphe(debit_par_verdict(releves), hauteur=150)

    gauche, droite = st.columns([5, 4], gap="large")
    with gauche:
        st.markdown(f"**Derniers appels**, LIST `{ctx.cles.recents()}`")
        recents = classements.recents(ctx.r, ctx.cles, 12)
        tableau([[x["instant"], x["app_id"], x["modele"], x["statut"], x["tokens"], nombre(x["cout"])] for x in recents],
                ["heure (UTC)", "application", "modèle", "statut", "tokens", "coût €"])
    with droite:
        st.markdown("**Fournisseurs** : échecs récents et suspensions, des clés à durée de vie")
        fournisseurs = [f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db)]
        etats = sante.etat(ctx.r, ctx.cles, fournisseurs)
        st.html("".join(S.pastille(f"{f} suspendu {e['suspendu']} s", S.STATUTS["erreur"]) if e["suspendu"] else
                        S.pastille(f"{f} en panne", S.STATUTS["refus"]) if e["panne"] else
                        S.pastille(f, S.STATUTS["ok"]) for f, e in etats.items()))
        tableau([[f, e["echecs"], f"{e['suspendu']} s" if e["suspendu"] else "non", f"{e['panne']} s" if e["panne"] else "—"]
                 for f, e in etats.items()],
                ["fournisseur", "échecs", "suspendu", "panne simulée"])
        actives = sessions.actives(ctx.r, ctx.cles, ctx.config.ttl_session)
        st.markdown(f"**Sessions d'agents actives : {len(actives)}**, ZSET `{ctx.cles.sessions_actives()}`")
        lignes = []
        for session_id, _ in actives[:5]:
            e = sessions.lire(ctx.r, ctx.cles, session_id)
            if e:
                lignes.append([session_id[:8], e.get("app_id"), e.get("etapes"), nombre(argent.en_euros(int(e.get("cout_micros", 0)))),
                               sessions.duree_restante(ctx.r, ctx.cles, session_id)])
        if lignes:
            tableau(lignes, ["session", "application", "étapes", "coût €", "expire (s)"])


VERDICTS_DU_GRAPHE = {"ok": "servis", "cache": "par le cache", "refus": "refusés", "erreurs": "erreurs"}


def debit_par_verdict(releves: list[dict]) -> alt.Chart:
    """Appels par seconde entre deux relevés, empilés par verdict (couleurs d'état, avec légende)."""
    lignes = []
    for avant, apres in zip(releves, releves[1:]):
        duree = max(apres["t"] - avant["t"], 0.5)
        for champ, nom in VERDICTS_DU_GRAPHE.items():
            # heure UTC sans fuseau : le navigateur l'affiche telle quelle, comme le tableau des derniers appels
            lignes.append({"t": pd.Timestamp(apres["t"], unit="s"), "verdict": nom,
                           "par_s": max(apres[champ] - avant[champ], 0) / duree})
    couleurs = alt.Scale(domain=list(VERDICTS_DU_GRAPHE.values()),
                         range=[S.STATUTS["ok"], S.STATUTS["cache"], S.STATUTS["refus"], S.STATUTS["erreur"]])
    return alt.Chart(pd.DataFrame(lignes), title=alt.Title("Appels par seconde, par verdict (trois dernières minutes, heure UTC)",
                                                          fontSize=13, fontWeight=600, anchor="start")).mark_area(
        interpolate="step-after", opacity=0.9).encode(
        alt.X("t:T", title=None, axis=alt.Axis(format="%H:%M:%S", labelAngle=0, tickCount=6)),
        alt.Y("par_s:Q", stack=True, title=None, axis=alt.Axis(format=",.0f")),
        alt.Color("verdict:N", scale=couleurs, legend=alt.Legend(title=None, orient="top")),
        tooltip=[alt.Tooltip("t:T", title="heure (UTC)", format="%H:%M:%S"), alt.Tooltip("verdict:N"),
                 alt.Tooltip("par_s:Q", title="appels/s", format=",.1f")])


def trafic():
    ctx = contexte()
    S.entete("Trafic en direct", "Des applications simulées appellent la passerelle en même temps. L'écran se met "
             "à jour toutes les deux secondes en ne lisant que Redis : compteurs du jour, derniers appels, état des "
             "fournisseurs et sessions ouvertes. Mettez un fournisseur en panne pour voir la passerelle le suspendre.")
    c = st.columns([1, 1, 1, 2])
    appels = c[0].number_input("Appels", 20, 2000, 300, 20)
    fils = c[1].number_input("Clients simultanés", 1, 32, 6)
    occupe = trafic_en_cours()["fil"] is not None and trafic_en_cours()["fil"].is_alive()
    c[2].write("")
    if c[2].button("Lancer le trafic", type="primary", disabled=occupe):
        lancer_le_trafic(int(appels), int(fils))
    with c[3].popover("Simuler une panne de fournisseur"):
        fournisseurs = [f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db)]
        f = st.selectbox("Fournisseur", fournisseurs, index=fournisseurs.index("aquilon") if "aquilon" in fournisseurs else 0)
        duree = st.slider("Durée (s)", 10, 120, 45)
        if st.button("Mettre en panne"):
            sante.declarer_panne(ctx.r, ctx.cles, f, duree)
            st.toast(f"{f} en panne pendant {duree} s : après {ctx.config.seuil_echecs} échecs, la passerelle le suspend.")
    panneau_en_direct()


# --- 3. historique et coûts ------------------------------------------------------------------------

def historique():
    ctx = contexte()
    S.entete("Historique et coûts", "Le journal des appels, lu dans Cassandra. Chaque question a sa table, et la "
             "requête ne lit qu'une partition : les appels d'une application un jour donné, ceux d'un modèle, la "
             "consommation d'une équipe sur un mois.")
    par_app, par_modele, par_equipe = st.tabs(["Par application", "Par modèle", "Par équipe"])
    aujourd_hui = maintenant().date()

    with par_app:
        c = st.columns(3)
        app_id = c[0].selectbox("Application", [a["app_id"] for a in APPLICATIONS], key="h_app")
        jour = c[1].date_input("Jour", aujourd_hui - timedelta(days=1), key="h_jour", format="DD/MM/YYYY")
        n = c[2].number_input("Lignes", 5, 200, 15, key="h_n")
        st.code("SELECT … FROM appels_par_application_jour WHERE app_id = ? AND jour = ? LIMIT ?", language="sql")
        lignes = journal.appels_de_l_application(ctx.db, app_id, jour, int(n))
        tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.modele_servi, l.statut, l.tokens_entree, l.tokens_sortie,
                  nombre(l.cout or 0), l.latence_ms, "oui" if l.session_id else ""] for l in lignes],
                ["heure (UTC)", "modèle", "statut", "entrée", "sortie", "coût €", "durée ms", "session"], defiler=True)
        st.caption(f"{journal.compter_appels(ctx.db, app_id, jour)} appels dans la partition ({app_id}, {jour}), "
                   "déjà triés du plus récent au plus ancien par la colonne de clustering appel_id DESC.")
        liste = journal.sessions_de_l_application(ctx.db, app_id, jour, 10)
        if liste:
            st.markdown("**Sessions d'agents de ce jour**")
            choix = st.selectbox("Session", liste, format_func=lambda s: f"{str(s.session_id)[:8]}…, {s.objet}, {s.etapes} étapes")
            st.code("SELECT … FROM appels_par_session WHERE session_id = ?", language="sql")
            tableau([[e.etape, instant_de(e.appel_id).strftime("%H:%M:%S"), e.acteur, e.modele_servi, e.statut,
                      e.tokens_entree + e.tokens_sortie, nombre(e.cout or 0)] for e in journal.etapes_de_la_session(ctx.db, choix.session_id)],
                    ["étape", "heure", "acteur", "modèle", "statut", "tokens", "coût €"], defiler=True)

    with par_modele:
        c = st.columns(4)
        modeles = sorted(m.modele_id for m in catalogue_c.tous_les_modeles(ctx.db))
        modele = c[0].selectbox("Modèle", modeles, index=modeles.index("aquilon-moyen") if "aquilon-moyen" in modeles else 0)
        jour = c[1].date_input("Jour", aujourd_hui, key="m_jour", format="DD/MM/YYYY")
        statut = c[2].selectbox("Statut", ["tous", "ok", "cache", "erreur", "interrompu"], index=3)
        n = c[3].number_input("Lignes", 5, 200, 12, key="m_n")
        st.code("SELECT … FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ?"
                + ("" if statut == "tous" else " AND statut = ?") + " LIMIT ?", language="sql")
        lignes = journal.appels_du_modele(ctx.db, modele, jour, None if statut == "tous" else statut, int(n))
        tableau([[instant_de(l.appel_id).strftime("%H:%M:%S"), l.statut, l.app_id, l.tokens_entree + l.tokens_sortie,
                  nombre(l.cout or 0), l.latence_ms, l.erreur or ""] for l in lignes],
                ["heure (UTC)", "statut", "application", "tokens", "coût €", "durée ms", "erreur"], defiler=True)
        st.caption("Le statut est la première colonne de clustering : les erreurs d'un modèle sont une tranche contiguë de la partition.")

    with par_equipe:
        c = st.columns(3)
        equipes = [e.equipe_id for e in comptes.lister_equipes(ctx.db) if e.equipe_id != "labo"]
        equipe = c[0].selectbox("Équipe", sorted(equipes), key="e_equipe")
        mois = c[1].text_input("Mois", mois_de(aujourd_hui))
        regroupement = c[2].selectbox("Regrouper par", ["jour", "application", "modèle"])
        st.code("SELECT … FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ?", language="sql")
        lignes = journal.usage_de_l_equipe(ctx.db, equipe, mois)
        groupes: dict[str, list] = defaultdict(lambda: [0, 0, 0, 0, Decimal(0)])
        for l in lignes:
            cle = {"jour": f"{en_date(l.jour):%d/%m}", "application": l.app_id, "modèle": l.modele_id}[regroupement]
            g = groupes[cle]
            g[0] += l.appels
            g[1] += l.appels_cache
            g[2] += l.erreurs
            g[3] += l.tokens_entree + l.tokens_sortie
            g[4] += l.cout
        df = pd.DataFrame([[k, *v[:4], float(v[4])] for k, v in groupes.items()],
                          columns=[regroupement, "appels", "dont cache", "erreurs", "tokens", "cout"])
        df = df.sort_values(regroupement if regroupement == "jour" else "cout", ascending=regroupement == "jour")
        if not df.empty:
            budget = comptes.lire_equipe(ctx.db, equipe).budget_mensuel
            c = st.columns(3)
            c[0].metric("Dépense du mois", argent.afficher_euros(sum(l.cout for l in lignes), 2))
            c[1].metric("Budget mensuel", argent.afficher_euros(budget, 2))
            c[2].metric("Lignes lues", len(lignes), help="toutes dans une seule partition (equipe_id, mois)")
            S.graphe(histogramme(df, regroupement, f"Coût par {regroupement}, en euros"))
        tableau(df.assign(cout=df["cout"].map(lambda x: nombre(x, 4))).rename(columns={"cout": "coût €"}).values.tolist(),
                [regroupement, "appels", "dont cache", "erreurs", "tokens", "coût €"], defiler=True)
        st.caption("La somme par jour, application ou modèle est faite ici, sur des lignes déjà consolidées : "
                   "Cassandra ne fait pas de regroupement.")


def histogramme(df: pd.DataFrame, regroupement: str, titre: str) -> alt.Chart:
    """Une seule série : barres fines, extrémité arrondie, grille discrète, infobulle ; pas de légende."""
    categorie = alt.Y if regroupement != "jour" else alt.X
    valeur = alt.X if regroupement != "jour" else alt.Y
    barres = alt.Chart(df, title=alt.Title(titre, fontSize=13, fontWeight=600, anchor="start")).mark_bar(
        color=S.SERIES[0], cornerRadiusEnd=4, size=14 if regroupement != "jour" else alt.Undefined).encode(
        categorie(f"{regroupement}:N", sort=None, title=None, axis=alt.Axis(labelAngle=0, labelLimit=180, ticks=False)),
        valeur("cout:Q", title=None, axis=alt.Axis(format=",.2f", domain=False)),
        tooltip=[alt.Tooltip(f"{regroupement}:N"), alt.Tooltip("appels:Q", format=","),
                 alt.Tooltip("cout:Q", title="coût (€)", format=",.4f")])
    hauteur = 240 if regroupement == "jour" else 26 * len(df) + 20
    return barres.properties(height=hauteur)


# --- 4. catalogue et classements -------------------------------------------------------------------

def catalogue():
    ctx = contexte()
    S.entete("Catalogue et classements", "La recherche de modèles croise des index Redis (ensembles par tâche, "
             "ensembles triés par prix, contexte et qualité) sans lire une seule fiche avant d'avoir le résultat. "
             "Les classements additionnent les classements quotidiens sur plusieurs jours.")
    recherche, palmares = st.tabs(["Recherche de modèles", "Classements"])
    with recherche:
        c = st.columns(4)
        taches = c[0].multiselect("Tâches (toutes requises)", TACHES, default=["code"])
        fournisseurs = ["tous", *sorted(f.fournisseur_id for f in catalogue_c.lister_fournisseurs(ctx.db))]
        fournisseur = c[1].selectbox("Fournisseur", fournisseurs)
        tri = c[2].selectbox("Trier par", ["prix", "qualite", "contexte"])
        limite = c[3].number_input("Résultats", 1, 24, 10)
        c = st.columns(3)
        prix_max = c[0].slider("Prix mixte maximal (€ par million de tokens)", 0.0, 20.0, 20.0, 0.25)
        contexte_min = c[1].select_slider("Contexte minimal (tokens)", [0, 8_000, 32_000, 128_000, 200_000, 1_000_000], 0)
        qualite_min = c[2].slider("Qualité minimale", 0, 100, 0)
        criteres = catalogue_r.Criteres(taches=tuple(taches), fournisseur=None if fournisseur == "tous" else fournisseur,
                                        prix_max=prix_max if prix_max < 20 else None, contexte_min=contexte_min or None,
                                        qualite_min=qualite_min or None, tri=tri, limite=int(limite))
        debut = time.perf_counter()
        resultats = catalogue_r.rechercher(ctx.r, ctx.cles, criteres)
        duree = (time.perf_counter() - debut) * 1000
        lignes = []
        for identifiant, score in resultats:
            nom, f, t, contexte_, qualite, pe, ps = catalogue_r.lire_champs(
                ctx.r, ctx.cles, identifiant, "nom", "fournisseur_id", "taches", "fenetre_contexte", "qualite", "prix_entree", "prix_sortie")
            lignes.append([identifiant, nom, f, t.replace(",", ", "), int(contexte_), int(qualite), f"{pe} / {ps}".replace(".", ","),
                           nombre(score, 4) if tri == "prix" else int(score)])
        tableau(lignes, ["modèle", "nom", "fournisseur", "tâches", "contexte", "qualité", "tarif entrée / sortie (€/M)",
                         {"prix": "prix mixte", "qualite": "qualité", "contexte": "contexte"}[tri]])
        st.caption(f"{len(resultats)} modèle(s) en {ms(duree)} ms.")
        S.graphe(prix_et_qualite(ctx, {identifiant for identifiant, _ in resultats}))
    with palmares:
        c = st.columns(2)
        jours_n = c[0].slider("Jours", 1, 7, 7)
        n = c[1].slider("Rang maximal", 3, 10, 5)
        jours = [(maintenant().date() - timedelta(days=i)).isoformat() for i in range(jours_n)]
        st.caption(f"ZUNIONSTORE des ZSET de chaque jour, du {jours[-1]} au {jours[0]}, puis ZRANGE … REV WITHSCORES.")
        appels = classements.palmares(ctx.r, ctx.cles, classements.MODELES_APPELS, jours, 10)
        if appels:
            df = pd.DataFrame([{"modele": m, "appels": int(v)} for m, v in appels])
            S.graphe(alt.Chart(df, title=alt.Title(f"Modèles les plus appelés sur {jours_n} jour(s)", fontSize=13,
                                                   fontWeight=600, anchor="start")).mark_bar(
                color=S.SERIES[0], cornerRadiusEnd=4, size=14).encode(
                alt.Y("modele:N", sort="-x", title=None, axis=alt.Axis(ticks=False, labelLimit=180)),
                alt.X("appels:Q", title=None, axis=alt.Axis(format=",.0f", domain=False)),
                tooltip=[alt.Tooltip("modele:N", title="modèle"), alt.Tooltip("appels:Q", format=",")]),
                hauteur=26 * len(df) + 20)
        colonnes = st.columns(3)
        for colonne, (nom, titre, membre, unite) in zip(colonnes, [
                (classements.MODELES_APPELS, "Modèles les plus appelés", "modèle", "appels"),
                (classements.MODELES_COUT, "Modèles les plus coûteux", "modèle", "coût"),
                (classements.APPS_COUT, "Applications qui dépensent le plus", "application", "coût")]):
            with colonne:
                st.markdown(f"**{titre}**")
                tableau([[rang, membre, int(score) if unite == "appels" else argent.afficher_euros(argent.en_euros(int(score)), 2)]
                         for rang, (membre, score) in enumerate(classements.palmares(ctx.r, ctx.cles, nom, jours, n), start=1)],
                        ["rang", membre, unite])


def prix_et_qualite(ctx, retenus: set[str]) -> alt.Chart:
    """Tous les modèles, prix mixte (échelle log) contre qualité, lus dans deux ZSET ; les retenus en couleur."""
    prix = dict(ctx.r.zrange(ctx.cles.idx_prix(), 0, -1, withscores=True))
    qualite = dict(ctx.r.zrange(ctx.cles.idx_qualite(), 0, -1, withscores=True))
    df = pd.DataFrame([{"modele": m, "prix": max(p, 0.01), "qualite": qualite.get(m, 0),
                        "groupe": "retenu par la recherche" if m in retenus else "autre modèle du catalogue"}
                       for m, p in prix.items()])
    couleurs = alt.Scale(domain=["retenu par la recherche", "autre modèle du catalogue"], range=[S.SERIES[0], "#b9c3bd"])
    base = alt.Chart(df, title=alt.Title(f"Prix et qualité des {len(df)} modèles du catalogue", fontSize=13,
                                         fontWeight=600, anchor="start",
                                         subtitle="prix mixte en euros par million de tokens (échelle logarithmique)",
                                         subtitleColor=S.ENCRE_2))
    x = alt.X("prix:Q", scale=alt.Scale(type="log"), title=None, axis=alt.Axis(format=",.2~f"))
    y = alt.Y("qualite:Q", scale=alt.Scale(zero=False), title="qualité")
    points = base.mark_circle(size=90, opacity=1, stroke="#ffffff", strokeWidth=1.5).encode(
        x, y, alt.Color("groupe:N", scale=couleurs, legend=alt.Legend(title=None, orient="top")),
        order=alt.Order("groupe:N", sort="descending"),
        tooltip=[alt.Tooltip("modele:N", title="modèle"), alt.Tooltip("prix:Q", title="prix mixte (€/M)", format=",.2f"),
                 alt.Tooltip("qualite:Q", title="qualité")])
    noms = base.transform_filter(alt.datum.groupe == "retenu par la recherche").mark_text(
        align="left", dx=8, fontSize=11, color=S.ENCRE).encode(x, y, text="modele:N")
    return (points + noms).properties(height=260) if len(retenus) <= 8 else points.properties(height=260)


# --- 5. laboratoire --------------------------------------------------------------------------------

def photo(ctx, appel_id, app_id: str, equipe_id: str, depart: int) -> list[str]:
    ligne = journal.lire_appel(ctx.db, appel_id)
    par_app = journal.lire_appel_de_l_application(ctx.db, app_id, instant_de(appel_id).date(), appel_id)
    return ["présent" if marqueur_de(ctx, appel_id) else "absent",
            euros(engage(ctx, equipe_id) - depart),
            "aucune ligne" if ligne is None else f"statut {ligne.statut}" + (f", coût {euros(ligne.cout)}" if ligne.cout is not None else ""),
            "aucune ligne" if par_app is None else f"statut {par_app.statut}"]


LIEUX = ["Redis : marqueur d'appel en cours", "Redis : budget engagé par cet appel",
         "Cassandra : appels_par_id", "Cassandra : appels_par_application_jour"]


def laboratoire():
    ctx = contexte()
    S.entete("Laboratoire", "Deux incidents qui touchent les deux bases à la fois. On arrête la passerelle entre "
             "deux écritures et on regarde ce qui reste dans chaque base avant de réparer ; puis on envoie des appels "
             "simultanés sur un budget presque épuisé.")
    arret, budget = st.tabs(["Arrêt entre deux écritures", "Appels simultanés sur un budget"])

    with arret:
        st.markdown("Un appel écrit dans cet ordre : **réservation** du budget (Redis), **intention** (Cassandra), "
                    "appel du **fournisseur**, **journal** (Cassandra), **solde** (Redis). On arrête la passerelle à "
                    "l'un des points intermédiaires.")
        point = st.radio("Point d'arrêt", list(POINTS_D_ARRET), format_func=lambda p: f"{p} : {POINTS_D_ARRET[p]}")
        app_id, equipe_id = "assistant-support", "support"
        if st.button("Envoyer un appel et arrêter la passerelle", type="primary"):
            depart = engage(ctx, equipe_id)
            d = Demande(cle_de_demonstration(app_id), f"Comment obtenir un duplicata de facture ? ({time.time():.0f})",
                        modele="aquilon-moyen", temperature=0.7, tokens_contexte=900, sortie_max=250)
            try:
                rep = Passerelle(ctx).traiter(d, point)
            except ArretSimule as erreur:
                rep = erreur.reponse
            if rep.appel_id is None:            # refusé avant toute écriture : rien à observer
                st.error(f"Appel refusé avant la réservation : {motif(rep.motif)}.")
                st.stop()
            st.session_state["labo"] = {"point": point, "appel_id": rep.appel_id, "depart": depart,
                                        "apres_arret": photo(ctx, rep.appel_id, app_id, equipe_id, depart), "reprise": None,
                                        "panneau": panneau.svg(panneau.depuis_reponse(rep, point))}
        labo = st.session_state.get("labo")
        if labo:
            if st.button("Lancer la réconciliation", disabled=labo["reprise"] is not None):
                debut = time.perf_counter()
                actions = synchronisation.reprendre_les_appels_interrompus(ctx)
                labo["reprise"] = ([a.split(" : ", 1)[-1] for a in actions], (time.perf_counter() - debut) * 1000,
                                   photo(ctx, labo["appel_id"], app_id, equipe_id, labo["depart"]))
            apres = labo["reprise"][2] if labo["reprise"] else ["—"] * 4
            st.markdown(f"**Arrêt « {labo['point']} »**, appel `{labo['appel_id']}`")
            S.dessin(labo["panneau"])
            tableau([[lieu, a, b] for lieu, a, b in zip(LIEUX, labo["apres_arret"], apres)],
                    ["où", "après l'arrêt", "après la réconciliation"])
            if labo["reprise"]:
                actions, duree, _ = labo["reprise"]
                for action in actions:
                    st.success(f"{action} ({ms(duree, 0)} ms)")
                ecarts = synchronisation.verifier(ctx)
                st.caption(f"Contrôle : écarts de catalogue {len(ecarts['catalogue'])}, budgets en désaccord "
                           f"{len(ecarts['budgets'])}, réservations en attente {len(ecarts['appels_en_cours'])}.")

    with budget:
        st.markdown("Une équipe de laboratoire reçoit un reliquat qui couvre deux appels. On envoie plusieurs appels "
                    "**au même instant** : la réservation sous `WATCH / MULTI / EXEC` doit en refuser assez pour que le "
                    "plafond ne soit jamais dépassé.")
        n = st.slider("Appels simultanés", 3, 16, 8)
        if st.button("Lancer les appels", type="primary"):
            cle = preparer_le_laboratoire(ctx)
            m = catalogue_c.lire_modele(ctx.db, "dedale-pro")
            contexte_joint, sortie_max = 3000, 800
            prompts = [f"Analyse la clause n° {i + 1} du contrat et signale les risques. ({time.time():.0f}-{i})" for i in range(n)]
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
            st.session_state["labo_budget"] = {
                "plafond": plafond, "depense": depense, "estimation": estimation, "reponses": reponses,
                "engage": controle.lire_budget(ctx.r, ctx.cles, "labo", mois)["engage"],
                "consigne": consultation.depense_du_mois(ctx, "labo", mois, aujourd_hui),
                "en_attente": len([1 for t, _ in controle.appels_en_cours(ctx.r, ctx.cles) if "|labo|" in t])}
        res = st.session_state.get("labo_budget")
        if res:
            c = st.columns(4)
            c[0].metric("Plafond (Cassandra)", euros(res["plafond"]))
            c[1].metric("Déjà engagé avant", euros(res["depense"]))
            c[2].metric("Coût maximal d'un appel", euros(res["estimation"]))
            servis = [r for r in res["reponses"] if r.accepte]
            c[3].metric("Appels servis", f"{len(servis)} sur {len(res['reponses'])}")
            S.graphe(jauge_du_budget(res))
            g, d = st.columns([1, 1], gap="large")
            with g:
                tableau([[i + 1, "servi" if r.accepte else f"refusé : {motif(r.motif)}", r.tentatives_budget,
                          euros(r.cout) if r.accepte else "—"] for i, r in enumerate(res["reponses"])],
                        ["appel", "verdict", "tentatives", "coût réel"])
            with d:
                tableau([["Redis", "engagé après le solde", euros(res["engage"]),
                          "≤ plafond" if res["engage"] <= res["plafond"] else "DÉPASSEMENT"],
                         ["Cassandra", "dépense consignée", euros(res["consigne"]),
                          "= Redis" if res["consigne"] == res["engage"] else "≠ Redis"],
                         ["Redis", "réservations en attente", str(res["en_attente"]), "aucune" if not res["en_attente"] else "à réconcilier"]],
                        ["base", "donnée", "valeur", "contrôle"])
            st.caption("Tentatives : passages par WATCH … EXEC ; une transaction annulée parce qu'un autre appel a "
                       "modifié le budget entre-temps est relue et rejouée. Le coût réel est inférieur au coût réservé : "
                       "le solde rend la différence au budget.")


def jauge_du_budget(res: dict) -> alt.Chart:
    """Une barre : ce qui était déjà engagé, puis chaque appel servi ; un trait marque le plafond."""
    en_euros = lambda micros: float(argent.en_euros(int(micros)))  # noqa: E731
    lignes = [{"part": "déjà engagé", "ordre": 0, "euros": en_euros(res["depense"]), "detail": "avant l'essai"}]
    for i, r in enumerate(res["reponses"], start=1):
        if r.accepte and r.cout is not None:
            lignes.append({"part": "appels servis", "ordre": i, "euros": float(r.cout), "detail": f"appel {i}"})
    df = pd.DataFrame(lignes)
    plafond = en_euros(res["plafond"])
    couleurs = alt.Scale(domain=["déjà engagé", "appels servis"], range=["#b9c3bd", S.SERIES[0]])
    titre = alt.Title("Budget de l'équipe de laboratoire après les appels simultanés", fontSize=13, fontWeight=600,
                      anchor="start", subtitle=f"{sum(r.accepte for r in res['reponses'])} appels servis, "
                      f"{sum(not r.accepte for r in res['reponses'])} refusés faute de budget ; le trait marque le plafond",
                      subtitleColor=S.ENCRE_2)
    barres = alt.Chart(df, title=titre).mark_bar(size=26, stroke="#ffffff", strokeWidth=2).encode(
        alt.X("sum(euros):Q", title=None, scale=alt.Scale(domain=[0, plafond * 1.04]), axis=alt.Axis(format=",.4f")),
        alt.Color("part:N", scale=couleurs, legend=alt.Legend(title=None, orient="top")),
        order=alt.Order("ordre:Q"),
        tooltip=[alt.Tooltip("detail:N", title="part"), alt.Tooltip("euros:Q", title="euros", format=",.6f")])
    trait = alt.Chart(pd.DataFrame([{"plafond": plafond}])).mark_rule(color=S.ENCRE, strokeWidth=2).encode(
        alt.X("plafond:Q"), tooltip=[alt.Tooltip("plafond:Q", title="plafond (€)", format=",.6f")])
    return (barres + trait).properties(height=34)


# --- 6. traces d'agents (partie 2) -----------------------------------------------------------------

COULEURS_DES_SPANS = {"etape": S.SERIES[0], "llm": S.SERIES[1], "outil": S.SERIES[2], "agent": S.SERIES[3]}


def _sessions_tracees(ctx, app_id: str, jour) -> tuple[list, set]:
    """Les sessions du jour, celles qui ont une trace d'abord (une lecture d'une ligne par session)."""
    sessions_ = journal.sessions_de_l_application(ctx.db, app_id, jour, 20)
    tracees = {s.session_id for s in sessions_ if ctx.db.executer(
        "SELECT span_id FROM spans_par_session WHERE session_id = ? LIMIT 1", [s.session_id]).one()}
    return sorted(sessions_, key=lambda s: (s.session_id not in tracees, -instant_de(s.session_id).timestamp())), tracees


def _gantt(noeuds) -> alt.Chart:
    from aiguilleur.services.traces import branche
    origine = min(n.span.debut for n in noeuds)
    lignes = []
    for rang, n in enumerate(noeuds):
        s = n.span
        debut = (s.debut - origine).total_seconds() * 1000
        nom = (s.modele or s.nom) if s.type == "llm" else s.nom
        lignes.append({"rang": rang, "libelle": f"{rang + 1:02d} {branche(n)}{nom}", "type": s.type, "debut": debut,
                       "fin": debut + max(s.duree_ms, 1), "duree": s.duree_ms, "statut": s.statut,
                       "acteur": s.acteur or "", "detail": s.erreur or (f"{s.tokens} tokens" if s.type == "llm" else "")})
    df = pd.DataFrame(lignes)
    echelle = alt.Scale(domain=list(COULEURS_DES_SPANS), range=list(COULEURS_DES_SPANS.values()))
    y = alt.Y("libelle:N", sort=alt.SortField("rang"), title=None,
              axis=alt.Axis(labelLimit=320, labelFont="Overpass Mono", labelFontSize=11, ticks=False, domain=False,
                            labelOverlap=False))
    barres = alt.Chart(df).mark_bar(cornerRadius=2, height=12).encode(
        y, alt.X("debut:Q", title="ms depuis le début de l'exécution", axis=alt.Axis(domain=False, format=",.0f")),
        alt.X2("fin:Q"),
        alt.Color("type:N", scale=echelle, legend=alt.Legend(orient="top", title=None)),
        opacity=alt.condition(alt.datum.statut == "ok", alt.value(1.0), alt.value(0.45)),
        tooltip=[alt.Tooltip("type:N"), alt.Tooltip("libelle:N", title="span"), alt.Tooltip("acteur:N"),
                 alt.Tooltip("duree:Q", title="durée (ms)"), alt.Tooltip("statut:N"), alt.Tooltip("detail:N")])
    echecs = alt.Chart(df[df["statut"] != "ok"]).mark_text(text="✕", color=S.STATUTS["erreur"], dx=8, fontSize=12,
                                                         align="left").encode(y, alt.X("fin:Q"))
    return (barres + echecs).properties(height=26 * len(df) + 40)


def traces_d_agents():
    from aiguilleur.redis_db import traces as traces_r
    from aiguilleur.services import traces
    from aiguilleur.simulation import agent as demo
    ctx = contexte()
    S.entete("Traces d'agents", "Une exécution d'agent est une session : ses étapes, ses appels de modèle (passés "
             "par la passerelle) et ses appels d'outils forment un arbre. Les spans terminés sont dans Cassandra, une "
             "partition par session ; ceux en cours sont dans Redis. L'agent de démonstration traite un ticket de "
             "support avec quatre rôles et trois outils simulés.")
    aujourd_hui = maintenant().date()
    c = st.columns([1, 1, 2])
    agents = [a["app_id"] for a in APPLICATIONS if a["type"] == "agent"]
    app_id = c[0].selectbox("Application", agents, index=agents.index(demo.APPLICATION))
    jour = c[1].date_input("Jour (UTC)", aujourd_hui, key="t_jour", format="DD/MM/YYYY")
    with c[2]:
        st.write("")
        if st.button("Exécuter l'agent de démonstration", type="primary", disabled=app_id != demo.APPLICATION):
            passerelle = Passerelle(ctx, FournisseursSimules(ctx, attendre=True))
            st.session_state["t_session"] = demo.executer(ctx, passerelle, cle_de_demonstration(demo.APPLICATION))
    sessions_, tracees = _sessions_tracees(ctx, app_id, jour)
    if not sessions_:
        st.info("Aucune session ce jour-là. Lancez l'agent de démonstration, ou envoyez des spans par l'API "
                "(POST /v1/traces/<session>/spans).")
        return
    voulue = st.session_state.get("t_session")
    index = next((i for i, s in enumerate(sessions_) if s.session_id == voulue), 0)
    choix = st.selectbox("Session", sessions_, index=index, format_func=lambda s: (
        f"{instant_de(s.session_id):%H:%M:%S}, {s.objet or 'sans objet'}, {s.etapes} appel(s)"
        + ("" if s.session_id in tracees else ", sans trace")))
    st.code("SELECT * FROM spans_par_session WHERE session_id = ?        -- Cassandra : spans terminés\n"
            f"HGETALL {ctx.cles.trace_ouverts('<session>')}                 -- Redis : spans en cours", language="sql")
    spans = traces.lire_spans(ctx, choix.session_id)
    if not spans:
        st.info("Cette session n'a pas de trace : elle vient du jeu de données de la partie 1, où seuls les appels "
                "de modèle sont journalisés (voir l'écran Historique).")
        return
    b = traces.bilan(spans)
    c = st.columns(6)
    c[0].metric("Spans", b["spans"])
    c[1].metric("Appels de modèle", b["llm"])
    c[2].metric("Appels d'outils", b["outils"])
    c[3].metric("Échecs", b["erreurs"])
    c[4].metric("Coût", f"{argent.en_micros(b['cout'])} µ€", help="1 µ€ = 0,000001 €")
    c[5].metric("Durée", f"{ms(b['duree_ms'] / 1000, 2)} s")
    noeuds = traces.a_plat(traces.arbre(spans))
    S.graphe(_gantt(noeuds))
    tableau([[traces.branche(n) + ((n.span.modele or n.span.nom) if n.span.type == "llm" else n.span.nom), n.span.type,
              n.span.acteur or "", n.span.duree_ms, n.span.statut,
              n.span.erreur or (f"{n.span.tokens} tokens, {argent.en_micros(n.span.cout)} µ€" if n.span.type == "llm" else
                                (f"{n.span.attributs['documents']} document" + ("s" if n.span.attributs["documents"] != "1" else "")
                                 if "documents" in n.span.attributs else ""))]
             for n in noeuds],
            ["span", "type", "acteur", "ms", "statut", "détail"], defiler=True)
    g, d = st.columns([1, 2], gap="large")
    avec_texte = [n for n in noeuds if n.span.entree or n.span.sortie]
    if avec_texte:
        detail = g.selectbox("Entrée et sortie d'un span", avec_texte, key="t_detail",
                             format_func=lambda n: f"{n.span.type} {(n.span.modele or n.span.nom)}" + (f", {n.span.acteur}" if n.span.acteur else ""))
        with d:
            st.markdown(f"**Entrée** : {detail.span.entree or '—'}")
            st.markdown(f"**Sortie** : {detail.span.sortie or '—'}")
            if detail.span.appel_id:
                st.caption(f"Appel {detail.span.appel_id}, le même identifiant que dans appels_par_id. Le texte des "
                           "spans a la même durée de vie que celui des appels (USING TTL).")

    st.subheader("Outils du jour", anchor=False)
    lignes = traces_r.outils_du_jour(ctx.r, ctx.cles, jour.isoformat())
    if not lignes:
        st.caption("Aucun appel d'outil enregistré ce jour-là.")
        return
    g, d = st.columns(2, gap="large")
    with g:
        st.caption(f"Redis : ZREVRANGE {ctx.cles.classement('outils', jour.isoformat())}, avec la durée cumulée et les échecs.")
        tableau([[l["outil"], l["appels"], ms(l["duree_moyenne_ms"], 1), l["erreurs"],
                  f"{100 * l['erreurs'] / l['appels']:.0f} %"] for l in lignes],
                ["outil", "appels", "durée moyenne ms", "échecs", "taux d'échec"])
    with d:
        from aiguilleur.cassandra_db import traces as traces_c
        outil = st.selectbox("Derniers appels de l'outil", [l["outil"] for l in lignes])
        st.caption("Cassandra : spans_par_outil_jour, partition (outil, jour), du plus récent au plus ancien.")
        tableau([[instant_de(l.span_id).strftime("%H:%M:%S"), l.statut, l.duree_ms, l.erreur or ""]
                 for l in traces_c.appels_de_l_outil(ctx.db, outil, jour, 8)], ["heure", "statut", "ms", "erreur"])


# --- vue d'ensemble -----------------------------------------------------------------------------------

def accueil():
    from aiguilleur.cassandra_db import schema
    from aiguilleur.redis_db import entretien
    ctx = contexte()
    S.entete("Aiguilleur", "Une passerelle entre les applications d'une entreprise et les fournisseurs de modèles de "
             "langage. Pour chaque appel, elle vérifie la clé, applique le quota et le budget de l'équipe, choisit le "
             "modèle, ressert une réponse déjà calculée quand elle le peut, puis consigne l'appel. Redis porte ce qui "
             "est lu à chaque appel ; Cassandra garde la référence et le journal.")
    S.dessin(panneau.schema_svg())
    mesures = _mesures_de_charge()
    if mesures is not None:
        un_client = mesures[(mesures.charge == "miss") & (mesures.travailleurs == 1) & (mesures.clients == 1)].iloc[0]
        meilleur = mesures.loc[mesures.debit_par_s.idxmax()]
        mixte = mesures[(mesures.charge == "mixte") & (mesures.travailleurs == 1) & (mesures.clients == 1)].iloc[0]
        c = st.columns(3)
        c[0].metric("Durée ajoutée par la passerelle, 95e centile", f"{ms(un_client.passerelle_p95_ms)} ms",
                    help="Un client, aucune réponse réutilisable ; temps de la passerelle et des deux bases, "
                         "sans le fournisseur. Détail dans l'écran Essais de charge.")
        c[1].metric("Débit mesuré sur un portable", f"{int(meilleur.debit_par_s):,} appels/s".replace(",", " "),
                    help=f"{int(meilleur.travailleurs)} processus, {int(meilleur.clients)} clients, réponses en cache.")
        c[2].metric("Appels servis par le cache, trafic mixte", f"{100 * mixte.part_cache:.0f} %".replace(".", ","),
                    help="500 questions tirées selon une loi de Zipf, 70 % à température 0.")
    g, d = st.columns(2, gap="large")
    with g:
        st.subheader("Redis, par famille de clés", anchor=False)
        tableau([[f"{ctx.cles.p}:{f}", t, n] for f, t, n in entretien.inventaire(ctx.r, ctx.cles)],
                ["famille de clés", "type", "clés"], defiler=True)
    with d:
        st.subheader("Cassandra, une table par question", anchor=False)
        tableau([[t["table"], t["partition"], t["clustering"]] for t in schema.decrire(ctx.db, ctx.config)],
                ["table", "clé de partition", "clustering"], defiler=True)


# --- essais de charge (partie 2) ------------------------------------------------------------------------

def _mesures_de_charge() -> pd.DataFrame | None:
    from aiguilleur.experiences.charge import RESULTATS
    chemin = RESULTATS / "charge_mesures.csv"
    return pd.read_csv(chemin) if chemin.exists() else None


NOMS_DES_CHARGES = {"miss": "sans réutilisation", "mixte": "trafic mixte", "hit": "tout en cache"}


def essais_de_charge():
    import json
    from aiguilleur.experiences.charge import RESULTATS
    S.entete("Essais de charge", "L'API mesurée de bout en bout : des clients HTTP en boucle fermée, chacun avec sa "
             "connexion et sa clé, contre 1 puis 4 processus du serveur. Les modèles simulés répondent sans attendre : "
             "le temps mesuré est celui de HTTP, de la passerelle et des deux bases.")
    df = _mesures_de_charge()
    if df is None:
        st.info("Aucune mesure : lancez `./aiguilleur charge` (une dizaine de minutes), puis rechargez la page.")
        return
    infos = json.loads((RESULTATS / "charge_machine.json").read_text(encoding="utf-8"))
    df["charge_nom"] = df["charge"].map(NOMS_DES_CHARGES)
    c = st.columns([2, 3, 2])
    processus = c[0].segmented_control("Serveur", sorted(df.travailleurs.unique()), default=int(df.travailleurs.max()),
                                       format_func=lambda t: f"{t} processus", key="ch_processus") or int(df.travailleurs.max())
    charge = c[1].segmented_control("Charge", list(NOMS_DES_CHARGES), default="miss", format_func=NOMS_DES_CHARGES.get,
                                    key="ch_charge") or "miss"
    choix = df[df.travailleurs == processus]
    g, d = st.columns(2, gap="large")
    with g:
        S.graphe(_courbes_de_debit(choix, processus), hauteur=240)
    with d:
        S.graphe(_centiles(choix[choix.charge == charge], NOMS_DES_CHARGES[charge]), hauteur=240)
    lignes = choix[choix.charge == charge]
    tableau([[int(l.clients), f"{l.debit_par_s:,.0f}".replace(",", " "), ms(l.client_p95_ms), ms(l.passerelle_p50_ms),
              ms(l.passerelle_p95_ms), ms(l.passerelle_p99_ms), f"{100 * l.part_cache:.1f} %".replace(".", ","),
              int(l.refus), int(l.erreurs)] for l in lignes.itertuples()],
            ["clients", "appels/s", "client p95 (ms)", "passerelle p50", "p95", "p99", "cache", "refus", "erreurs"])
    st.caption(f"Mesures du {infos['date']} : {int(df.requetes.sum()):,} requêtes".replace(",", " ")
               + f", {infos['processeur']}, {infos['coeurs_logiques']} cœurs logiques, Python {infos['python']}. "
               "Clients, serveur et bases partagent ce poste : au-delà de 16 clients, le débit est une borne basse. "
               "Protocole et tableau complet : resultats/charge_resume.md.")


def _courbes_de_debit(df: pd.DataFrame, processus: int) -> alt.Chart:
    couleurs = alt.Scale(domain=list(NOMS_DES_CHARGES.values()), range=S.SERIES[:3])
    base = alt.Chart(df, title=alt.Title(f"Appels servis par seconde, {processus} processus", fontSize=13,
                                         fontWeight=600, anchor="start", subtitle="selon le nombre de clients simultanés",
                                         subtitleColor=S.ENCRE_2))
    x = alt.X("clients:O", title=None, axis=alt.Axis(labelAngle=0))
    lignes = base.mark_line(strokeWidth=2).encode(x, alt.Y("debit_par_s:Q", title=None, axis=alt.Axis(format=",.0f")),
                                                  alt.Color("charge_nom:N", scale=couleurs,
                                                            legend=alt.Legend(title=None, orient="top")))
    points = base.mark_circle(size=70, opacity=1, stroke="#ffffff", strokeWidth=1.5).encode(
        x, alt.Y("debit_par_s:Q"), alt.Color("charge_nom:N", scale=couleurs, legend=None),
        tooltip=[alt.Tooltip("charge_nom:N", title="charge"), alt.Tooltip("clients:O"),
                 alt.Tooltip("debit_par_s:Q", title="appels/s", format=",.0f")])
    return lignes + points


def _centiles(df: pd.DataFrame, nom: str) -> alt.Chart:
    long = df.melt(id_vars=["clients"], value_vars=["passerelle_p50_ms", "passerelle_p95_ms", "passerelle_p99_ms"],
                   var_name="centile", value_name="ms")
    long["centile"] = long["centile"].map({"passerelle_p50_ms": "50e centile", "passerelle_p95_ms": "95e centile",
                                           "passerelle_p99_ms": "99e centile"})
    teintes = alt.Scale(domain=["50e centile", "95e centile", "99e centile"], range=["#9cc3f0", "#4f8fdc", "#1f5fae"])
    base = alt.Chart(long, title=alt.Title(f"Durée dans la passerelle (ms), {nom}", fontSize=13, fontWeight=600,
                                           anchor="start", subtitle="hors attente du fournisseur, selon le nombre de clients",
                                           subtitleColor=S.ENCRE_2))
    x = alt.X("clients:O", title=None, axis=alt.Axis(labelAngle=0))
    y = alt.Y("ms:Q", title=None, axis=alt.Axis(format=",.0f"))
    return (base.mark_line(strokeWidth=2).encode(x, y, alt.Color("centile:N", scale=teintes,
                                                                 legend=alt.Legend(title=None, orient="top")))
            + base.mark_circle(size=60, opacity=1, stroke="#ffffff", strokeWidth=1.5).encode(
                x, y, alt.Color("centile:N", scale=teintes, legend=None),
                tooltip=[alt.Tooltip("centile:N"), alt.Tooltip("clients:O"), alt.Tooltip("ms:Q", format=",.2f")]))
