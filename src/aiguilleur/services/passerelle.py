"""Traitement d'un appel par la passerelle.

Ordre des opérations, et base sollicitée à chaque étape :

     1. clé d'API            Redis      profil en cache (HASH) ; à défaut Cassandra, puis mise en cache
     2. quota                Redis      compteur de la fenêtre (INCR + EXPIRE)
     3. session              Redis      état de la session (HASH), numéro d'étape (HINCRBY)
     4. modèle               Redis      modèle demandé et autorisé (SISMEMBER), sinon le moins cher
                                        pour la tâche (intersection d'index) ; fiche (HASH)
     5. cache de réponses    Redis      réponse déjà calculée pour une requête identique (GET)
     6. budget               Redis      réservation du coût maximal (WATCH / MULTI / EXEC)
     7. intention            Cassandra  ligne « en_cours » dans appels_par_id, avec durée de vie
     8. fournisseur          —          appel, repli sur les modèles de secours, suspension (Redis)
     9. journal              Cassandra  issue de l'appel dans toutes les tables du journal
    10. solde                Redis      budget, classements, compteurs, flux, session, cache (une transaction)
    11. résumé de session    Cassandra  ligne de résumé réécrite

Les contrôles (1 à 6) ne touchent que Redis quand le profil est en cache : un appel refusé
n'atteint ni Cassandra ni un fournisseur. La réservation (6) précède toute dépense ; le journal
(9) est écrit avant le solde (10), de sorte qu'une dépense soldée a toujours sa trace.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal

from .. import argent
from ..cassandra_db import journal
from ..connexions import Contexte
from ..domaine import (CACHE, EN_COURS, ERREUR, INTERROMPU, OK, REFUS_BUDGET, REFUS_CLE, REFUS_MODELE,
                       REFUS_QUOTA, REFUS_REVOQUEE, Appel, Demande, Modele, Operation, Reponse, instant_de,
                       maintenant, mois_de, nouvel_identifiant)
from ..empreintes import compter_tokens, empreinte_cle, empreinte_requete
from ..redis_db import cache, classements, controle, sessions
from ..redis_db import catalogue as catalogue_r
from ..redis_db import fournisseurs as sante
from ..simulation.fournisseurs import ErreurFournisseur, FournisseursSimules
from . import ArretSimule, consultation, traces

POINTS_D_ARRET = {
    "apres_reservation": "budget réservé dans Redis, rien encore dans Cassandra",
    "apres_intention": "intention écrite dans Cassandra, fournisseur pas encore sollicité",
    "apres_fournisseur": "le fournisseur a répondu, rien n'est encore consigné",
    "pendant_journal": "consignation à moitié faite dans Cassandra",
    "apres_journal": "appel consigné dans Cassandra, budget pas encore soldé dans Redis",
}

LONGUEUR_TEXTE = 2000          # on ne garde qu'un extrait du prompt et de la réponse


def heure_de(instant: datetime) -> str:
    return instant.strftime("%Y%m%d%H")


def resume_pour_le_flux(a: Appel) -> dict:
    return {"appel_id": str(a.appel_id), "instant": a.instant.strftime("%H:%M:%S"), "app_id": a.app_id,
            "modele": a.modele or "", "statut": a.statut, "tokens": a.tokens_entree + a.tokens_sortie,
            "cout": str(a.cout), "latence_ms": a.latence_ms}


def mettre_en_file_l_issue(t, ctx: Contexte, a: Appel, montant_reserve: int | None, reponse_a_cacher: dict | None = None,
                           echange: str | None = None, economie_micros: int = 0) -> None:
    """Met en file, dans la transaction `t`, tout ce que l'issue d'un appel change dans Redis.

    Solde de la réservation et retrait du marqueur, classements, compteurs de l'heure et du jour,
    flux des derniers appels, état de la session, mise en cache de la réponse.
    """
    cles, cfg = ctx.cles, ctx.config
    instant = a.instant
    jour, heure, epoch = instant.date().isoformat(), heure_de(instant), time.time()
    cout_micros = argent.en_micros(a.cout)
    if montant_reserve is not None:
        controle.solder(t, cles, a.equipe_id, mois_de(instant), cout_micros, montant_reserve, a.appel_id)
    if a.statut == OK:
        classements.noter_appel(t, cles, jour, a.modele, a.app_id, cout_micros, a.latence_ms)
    champs = {"appels": 1, {OK: "ok", CACHE: "cache", ERREUR: "erreurs", INTERROMPU: "interrompus"}[a.statut]: 1}
    if a.statut == CACHE:
        champs["tokens_economises"] = a.tokens_entree + a.tokens_sortie
        champs["micros_economises"] = economie_micros
    classements.compter(t, cles, heure, jour, champs)
    classements.pousser_recent(t, cles, resume_pour_le_flux(a), cfg.recents_gardes)
    if a.session_id and echange is not None:
        sessions.noter_etape(t, cles, a.session_id, a.tokens_entree + a.tokens_sortie, cout_micros,
                             echange, cfg.ttl_session, cfg.messages_gardes, epoch)
    if reponse_a_cacher is not None and a.empreinte_requete:
        t.set(cles.cache_reponse(a.empreinte_requete), json.dumps(reponse_a_cacher, ensure_ascii=False),
              ex=cfg.ttl_cache)


def appliquer_dans_redis(ctx: Contexte, a: Appel, montant_reserve: int | None, reponse_a_cacher: dict | None = None,
                         echange: str | None = None, economie_micros: int = 0) -> None:
    """Répercute dans Redis l'issue d'un appel consigné : une seule transaction MULTI/EXEC.

    Tout passe ou rien ne passe. Le retrait du marqueur d'appel en cours fait partie de la
    transaction ; la réconciliation peut donc rejouer cette fonction pour un appel dont le
    marqueur existe encore, sans risque de compter deux fois.
    """
    with ctx.r.pipeline() as t:
        mettre_en_file_l_issue(t, ctx, a, montant_reserve, reponse_a_cacher, echange, economie_micros)
        t.execute()


class Passerelle:
    def __init__(self, ctx: Contexte, fournisseurs: FournisseursSimules | None = None):
        self.ctx = ctx
        self.fournisseurs = fournisseurs or FournisseursSimules(ctx)

    # --- outils ----------------------------------------------------------------------------------

    @contextmanager
    def _op(self, rep: Reponse, base: str, operation: str):
        """Chronomètre une étape et l'ajoute à la trace de l'appel."""
        ligne = Operation(base, operation, "")
        debut = time.perf_counter()
        try:
            yield ligne
        finally:
            ligne.duree_ms = (time.perf_counter() - debut) * 1000
            rep.trace.append(ligne)

    def _refuser(self, rep: Reponse, motif: str, instant: datetime) -> Reponse:
        """Un refus est compté dans Redis mais n'est pas consigné dans le journal."""
        rep.verdict, rep.motif = "refuse", motif
        with self._op(rep, "Redis", "HINCRBY …:stats:heure:<h> refus 1 (et …:stats:jour:<j>)") as op:
            classements.compter_maintenant(self.ctx.r, self.ctx.cles, heure_de(instant), instant.date().isoformat(),
                                           {"refus": 1, f"refus_{motif}": 1})
            op.resultat = "refus compté ; rien dans le journal, aucun fournisseur sollicité"
        return rep

    def _arret(self, point: str, demande: str | None, rep: Reponse) -> None:
        if demande == point:
            erreur = ArretSimule(f"arrêt simulé : {POINTS_D_ARRET[point]}")
            erreur.reponse = rep
            raise erreur

    # --- traitement ------------------------------------------------------------------------------

    def traiter(self, d: Demande, arret: str | None = None) -> Reponse:
        """Traite une demande. `arret` nomme un point où simuler un arrêt brutal (voir POINTS_D_ARRET)."""
        rep = Reponse(verdict="refuse")
        debut, instant = time.perf_counter(), maintenant()
        attente_avant = getattr(self.fournisseurs, "attente_cumulee", 0.0)
        try:
            self._traiter(d, arret, rep)
            if d.tracer and d.session_id and rep.motif != "session_close":
                self._tracer(d, rep, instant, int((time.perf_counter() - debut) * 1000))
            return rep
        finally:
            attente = getattr(self.fournisseurs, "attente_cumulee", 0.0) - attente_avant
            rep.passerelle_ms = (time.perf_counter() - debut - attente) * 1000

    def _traiter(self, d: Demande, arret: str | None, rep: Reponse) -> Reponse:
        ctx = self.ctx
        r, cles, db, cfg = ctx.r, ctx.cles, ctx.db, ctx.config
        instant = maintenant()
        epoch, mois = instant.timestamp(), mois_de(instant)

        # 1. Clé d'API : profil en cache, sinon référence Cassandra puis mise en cache -------------
        empreinte = empreinte_cle(d.cle)
        court = empreinte[:8] + "…"
        with self._op(rep, "Redis", f"HGETALL {cles.profil(court)}") as op:
            profil = controle.lire_profil(r, cles, empreinte)
            op.resultat = "profil trouvé dans le cache" if profil else "absent du cache"
        if not profil:
            with self._op(rep, "Cassandra", "SELECT … FROM cles_api WHERE empreinte = ? ; SELECT … FROM applications WHERE app_id = ?") as op:
                profil, modeles_autorises = consultation.profil_de_reference(ctx, empreinte)
                op.resultat = "clé inconnue" if profil["statut"] == "inconnue" else f"application {profil['app_id']}, clé {profil['statut']}"
            with self._op(rep, "Redis", f"HSET {cles.profil(court)} … ; SADD …:app:<id>:modeles … ; EXPIRE {cfg.ttl_profil}") as op:
                consultation.mettre_en_cache_le_profil(ctx, empreinte, profil, modeles_autorises)
                op.resultat = "profil mis en cache"
        if profil["statut"] == "inconnue":
            return self._refuser(rep, REFUS_CLE, instant)
        if profil["statut"] != "active":
            return self._refuser(rep, REFUS_REVOQUEE, instant)
        app_id, equipe_id, quota = profil["app_id"], profil["equipe_id"], int(profil["quota_par_minute"])

        # 2. Quota : compteur de la fenêtre courante --------------------------------------------------
        with self._op(rep, "Redis", f"INCR {cles.quota(court, int(epoch // cfg.fenetre_quota))} ; EXPIRE {2 * cfg.fenetre_quota}") as op:
            autorise, compte, _ = controle.compter_appel(r, cles, empreinte, quota, cfg.fenetre_quota, epoch)
            op.resultat = f"{compte} appel(s) dans la fenêtre, quota {quota}"
        rep.quota_restant = max(0, quota - compte)
        if not autorise:
            return self._refuser(rep, REFUS_QUOTA, instant)

        # 3. Session : elle doit être ouverte ; son numéro d'étape est attribué de façon atomique -----
        etape = None
        if d.session_id:
            with self._op(rep, "Redis", f"HGETALL {cles.session(d.session_id)} ; HINCRBY … etapes 1") as op:
                etat = sessions.lire(r, cles, d.session_id)
                if not etat or etat.get("app_id") != app_id:
                    op.resultat = "session close ou inconnue"
                else:
                    etape = sessions.prendre_numero_d_etape(r, cles, d.session_id)
                    op.resultat = f"session ouverte, étape n° {etape}"
            if etape is None:
                return self._refuser(rep, "session_close", instant)

        # 4. Modèle : celui qui est demandé, sinon le moins cher pour la tâche ----------------------
        if d.modele:
            with self._op(rep, "Redis", f"SISMEMBER {cles.app_modeles(app_id)} {d.modele}") as op:
                permis = controle.modele_autorise(r, cles, app_id, d.modele)
                op.resultat = "modèle autorisé" if permis else "modèle non autorisé pour cette application"
            if not permis:
                return self._refuser(rep, REFUS_MODELE, instant)
            modele_id = d.modele
        else:
            with self._op(rep, "Redis", f"ZINTERSTORE (tâche {d.tache} ∩ actifs ∩ autorisés, poids sur le prix) ; ZRANGE 0 0") as op:
                candidats = catalogue_r.rechercher(r, cles, catalogue_r.Criteres(
                    taches=(d.tache,), autorises_pour=app_id, tri="prix", limite=1))
                op.resultat = f"le moins cher : {candidats[0][0]}" if candidats else "aucun modèle ne convient"
            if not candidats and catalogue_r.nombre_de_modeles(r, cles) == 0:
                # Redis a redémarré à vide : les index n'existent plus. On les reconstruit depuis la référence.
                with self._op(rep, "Cassandra", "SELECT * FROM modeles ; SELECT … FROM fournisseurs") as op:
                    bilan = consultation.reconstruire_catalogue(ctx)
                    op.resultat = f"catalogue Redis vide : {bilan['modeles']} fiches et leurs index reconstruits (une transaction)"
                with self._op(rep, "Redis", "ZINTERSTORE … ; ZRANGE 0 0 (nouvelle recherche)") as op:
                    candidats = catalogue_r.rechercher(r, cles, catalogue_r.Criteres(
                        taches=(d.tache,), autorises_pour=app_id, tri="prix", limite=1))
                    op.resultat = f"le moins cher : {candidats[0][0]}" if candidats else "aucun modèle ne convient"
            if not candidats:
                return self._refuser(rep, "aucun_modele", instant)
            modele_id = candidats[0][0]
        with self._op(rep, "Redis", f"HGETALL {cles.modele(modele_id)}") as op:
            m, origine = consultation.fiche_modele(ctx, modele_id)
            op.resultat = "modèle inconnu" if m is None else (
                f"fiche lue ({'cache' if origine == 'redis' else 'relue dans Cassandra'}), "
                f"tarif {argent.fr(m.tarif.prix_entree)} / {argent.fr(m.tarif.prix_sortie)} € par million de tokens")
        if m is None:
            return self._refuser(rep, "modele_inconnu", instant)

        tokens_entree = compter_tokens(d.prompt) + d.tokens_contexte
        parametres = {"temperature": str(d.temperature), "sortie_max": str(d.sortie_max)}
        if d.tokens_contexte:
            parametres["tokens_contexte"] = str(d.tokens_contexte)
        if not d.modele:
            parametres["routage"] = "automatique"
        appel = Appel(nouvel_identifiant(), app_id, equipe_id, EN_COURS, d.tache, m.modele_id, parametres=parametres,
                      prompt=d.prompt[:LONGUEUR_TEXTE], session_id=d.session_id, etape=etape, acteur=d.acteur)
        rep.appel_id = appel.appel_id

        # 5. Cache de réponses : seulement pour une requête déterministe (température nulle) --------
        reutilisable = d.temperature == 0 and profil.get("cache", "oui") == "oui" and m.statut == "actif"
        if reutilisable:
            with self._op(rep, "Redis", f"GET {cles.cache_generation(m.modele_id)} ; GET …:cache:rep:<empreinte de la requête>") as op:
                generation = cache.generation(r, cles, m.modele_id)
                appel.empreinte_requete = empreinte_requete(m.modele_id, generation, d.tache, d.temperature,
                                                            d.sortie_max, d.prompt, d.tokens_contexte)
                trouve = cache.lire(r, cles, appel.empreinte_requete)
                op.resultat = (f"réponse en cache (expire dans {cache.duree_restante(r, cles, appel.empreinte_requete)} s)"
                               if trouve else f"pas de réponse en cache (génération {generation})")
            if trouve:
                return self._servir_depuis_le_cache(d, rep, appel, m, trouve)

        # 6. Budget : réservation du coût maximal de l'appel ------------------------------------------
        with self._op(rep, "Redis", "HGETALL des fiches de repli ; SISMEMBER (autorisés)") as op:
            chaine = [m]
            for secours_id in m.secours:
                secours, _ = consultation.fiche_modele(ctx, secours_id)
                if secours and controle.modele_autorise(r, cles, app_id, secours_id):
                    chaine.append(secours)
            op.resultat = "chaîne d'essai : " + " → ".join(c.modele_id for c in chaine)
        estimation = max(c.cout(tokens_entree, min(d.sortie_max, c.sortie_max)) for c in chaine)
        reserve = argent.en_micros(estimation)
        appel.cout_estime = estimation
        with self._op(rep, "Redis", f"WATCH {cles.budget(equipe_id, mois)} ; HMGET plafond engage ; MULTI ; HINCRBY engage {reserve} ; ZADD …:appels:en_cours ; EXEC") as op:
            reservation = controle.reserver(r, cles, equipe_id, mois, reserve, appel.appel_id, epoch)
            if not reservation.connu:
                op.resultat = "budget du mois absent de Redis"
        if not reservation.connu:
            with self._op(rep, "Cassandra", "SELECT budget_mensuel FROM equipes ; lecture du journal du mois") as op:
                etat = consultation.reconstruire_budget(ctx, equipe_id, mois, instant.date())
                op.resultat = (f"budget reconstruit : {argent.texte(etat['depense'])} dépensés sur "
                               f"{argent.texte(etat['plafond'])}") if etat else "équipe inconnue"
            if not etat:
                return self._refuser(rep, "equipe_inconnue", instant)
            with self._op(rep, "Redis", "WATCH … ; MULTI ; HINCRBY engage ; ZADD …:appels:en_cours ; EXEC") as op:
                reservation = controle.reserver(r, cles, equipe_id, mois, reserve, appel.appel_id, epoch)
        rep.trace[-1].resultat = (
            f"{argent.texte(reserve)} réservés en {reservation.tentatives} tentative(s) ; engagé "
            f"{argent.texte(reservation.engage)} sur {argent.texte(reservation.plafond)}"
            if reservation.acceptee else
            f"refus : {argent.texte(reservation.engage)} déjà engagés + {argent.texte(reserve)} "
            f"dépasseraient {argent.texte(reservation.plafond)}")
        rep.budget_restant = argent.en_euros(reservation.reste)
        rep.tentatives_budget = reservation.tentatives
        if not reservation.acceptee:
            return self._refuser(rep, REFUS_BUDGET, instant)
        self._arret("apres_reservation", arret, rep)

        # 7. Intention : la trace existe avant que l'argent ne soit dépensé --------------------------
        with self._op(rep, "Cassandra", f"INSERT INTO appels_par_id (…, statut) VALUES (…, 'en_cours') USING TTL {cfg.ttl_intention}") as op:
            journal.ouvrir_appel(db, appel, cfg.ttl_intention)
            op.resultat = f"intention {appel.appel_id} écrite"
        self._arret("apres_intention", arret, rep)

        # 8. Fournisseur, avec repli sur les modèles de secours --------------------------------------
        servi: Modele | None = None
        resultat = None
        for candidat in chaine:
            if candidat.statut != "actif":
                appel.essais.append(f"{candidat.modele_id}:inactif")
                continue
            with self._op(rep, "Redis", f"TTL {cles.fournisseur_suspendu(candidat.fournisseur_id)}") as op:
                reste = sante.reste_de_suspension(r, cles, candidat.fournisseur_id)
                op.resultat = f"fournisseur suspendu encore {reste} s : on passe au suivant" if reste else "fournisseur disponible"
            if reste:
                appel.essais.append(f"{candidat.modele_id}:suspendu")
                continue
            nature = self.fournisseurs.nature(candidat)          # « simulé » ou « réel » (connecteur HTTP)
            with self._op(rep, "Fournisseur", f"appel de {candidat.modele_id} chez {candidat.fournisseur_id} ({nature})") as op:
                try:
                    options = {"messages": d.messages} if d.messages else {}
                    resultat = self.fournisseurs.appeler(candidat, d.prompt, d.sortie_max, d.temperature,
                                                         d.tokens_contexte, **options)
                    op.resultat = (f"{resultat.tokens_entree} + {resultat.tokens_sortie} tokens, {resultat.latence_ms} ms "
                                   f"(durée {'simulée' if nature == 'simulé' else 'mesurée'})")
                except ErreurFournisseur as erreur:
                    op.resultat = f"échec : {erreur}"
            if resultat is not None:
                with self._op(rep, "Redis", f"DEL {cles.fournisseur_echecs(candidat.fournisseur_id)}") as op:
                    sante.noter_succes(r, cles, candidat.fournisseur_id)
                    op.resultat = "compteur d'échecs remis à zéro"
                appel.essais.append(candidat.modele_id)
                servi = candidat
                break
            with self._op(rep, "Redis", f"INCR {cles.fournisseur_echecs(candidat.fournisseur_id)} ; EXPIRE 60 ; au seuil : SET …:suspendu NX EX {cfg.duree_suspension}") as op:
                echecs, suspension = sante.noter_echec(r, cles, candidat.fournisseur_id, cfg.seuil_echecs, cfg.duree_suspension)
                op.resultat = f"{echecs} échec(s)" + (f" : fournisseur suspendu {cfg.duree_suspension} s" if suspension else "")
            appel.essais.append(f"{candidat.modele_id}:echec")
        self._arret("apres_fournisseur", arret, rep)

        # 9. Journal : l'issue de l'appel, dans Cassandra ---------------------------------------------
        if servi is not None:
            appel.statut, appel.modele_servi, appel.fournisseur_id = OK, servi.modele_id, servi.fournisseur_id
            appel.tokens_entree, appel.tokens_sortie = resultat.tokens_entree, resultat.tokens_sortie
            appel.cout = servi.cout(resultat.tokens_entree, resultat.tokens_sortie)
            appel.latence_ms, appel.reponse = resultat.latence_ms, resultat.texte[:LONGUEUR_TEXTE]
        else:
            appel.statut, appel.tokens_entree = ERREUR, tokens_entree
            appel.erreur = "aucun fournisseur disponible (" + ", ".join(appel.essais) + ")"
        tables = "appels_par_application_jour, appels_par_modele_jour" + (", appels_par_session" if appel.session_id else "") + ", appels_par_id"
        with self._op(rep, "Cassandra", f"INSERT INTO {tables} ; UPDATE appels_par_id USING TTL {cfg.ttl_prompt} SET prompt, reponse") as op:
            ecritures = journal.clore_appel(db, appel, cfg.ttl_prompt, s_arreter_avant_la_fin=(arret == "pendant_journal"))
            op.resultat = f"{ecritures} écriture(s), statut « {appel.statut} », coût {argent.fr(appel.cout)} €"
        self._arret("pendant_journal", arret, rep)
        self._arret("apres_journal", arret, rep)

        # 10. Solde et compteurs : une transaction Redis ---------------------------------------------
        a_cacher = None
        if servi is not None and reutilisable and servi.modele_id == m.modele_id:
            a_cacher = {"texte": resultat.texte, "tokens_entree": resultat.tokens_entree,
                        "tokens_sortie": resultat.tokens_sortie, "modele": servi.modele_id,
                        "appel_d_origine": str(appel.appel_id)}
        echange = f"{d.acteur or 'agent'} : {d.prompt[:80]}" if d.session_id else None
        with self._op(rep, "Redis", "MULTI ; HINCRBY budget engage (coût réel − réservé) ; ZREM …:appels:en_cours ; ZINCRBY ×4 classements ; HINCRBY stats ; LPUSH + LTRIM flux"
                      + (" ; HINCRBY + EXPIRE session ; LPUSH + LTRIM échanges" if d.session_id else "")
                      + (f" ; SET …:cache:rep:… EX {cfg.ttl_cache}" if a_cacher else "") + " ; EXEC") as op:
            appliquer_dans_redis(ctx, appel, reserve, a_cacher, echange)
            op.resultat = (f"budget soldé : {argent.texte(reserve)} réservés, {argent.fr(appel.cout)} € réels"
                           + (" ; réponse mise en cache" if a_cacher else ""))

        # 11. Résumé de session, dans Cassandra -------------------------------------------------------
        if d.session_id:
            self._resumer_la_session(rep, appel)

        rep.verdict = "servi" if servi is not None else "erreur"
        rep.motif = "" if servi is not None else appel.erreur
        rep.modele_servi, rep.fournisseur_id = appel.modele_servi, appel.fournisseur_id
        rep.texte = appel.reponse or ""
        rep.tokens_entree, rep.tokens_sortie = appel.tokens_entree, appel.tokens_sortie
        rep.cout, rep.latence_ms, rep.essais = appel.cout, appel.latence_ms, appel.essais
        rep.budget_restant = argent.en_euros(max(0, reservation.plafond - reservation.engage + reserve - argent.en_micros(appel.cout)))
        return rep

    # --- variantes -------------------------------------------------------------------------------

    def _servir_depuis_le_cache(self, d: Demande, rep: Reponse, appel: Appel, m: Modele, trouve: dict) -> Reponse:
        """La réponse existe déjà : aucun fournisseur sollicité, aucun coût, mais l'appel est consigné."""
        ctx = self.ctx
        appel.statut, appel.modele_servi, appel.fournisseur_id = CACHE, m.modele_id, m.fournisseur_id
        appel.tokens_entree, appel.tokens_sortie = trouve["tokens_entree"], trouve["tokens_sortie"]
        appel.cout, appel.cout_estime, appel.latence_ms = Decimal(0), Decimal(0), 0
        appel.reponse = trouve["texte"][:LONGUEUR_TEXTE]
        tables = "appels_par_application_jour, appels_par_modele_jour" + (", appels_par_session" if appel.session_id else "") + ", appels_par_id"
        with self._op(rep, "Cassandra", f"INSERT INTO {tables} (statut 'cache', coût 0)") as op:
            ecritures = journal.clore_appel(ctx.db, appel, ctx.config.ttl_prompt)
            op.resultat = f"{ecritures} écriture(s)"
        echange = f"{d.acteur or 'agent'} : {d.prompt[:80]}" if d.session_id else None
        with self._op(rep, "Redis", "MULTI ; HINCRBY stats (appels, cache, tokens_economises) ; LPUSH + LTRIM flux ; EXEC") as op:
            economie = m.cout(appel.tokens_entree, appel.tokens_sortie)
            appliquer_dans_redis(ctx, appel, None, None, echange, argent.en_micros(economie))
            op.resultat = f"économie : {argent.fr(economie)} € et un appel au fournisseur"
        if d.session_id:
            self._resumer_la_session(rep, appel)
        rep.verdict, rep.modele_servi, rep.fournisseur_id = "cache", m.modele_id, m.fournisseur_id
        rep.texte, rep.tokens_entree, rep.tokens_sortie = trouve["texte"], appel.tokens_entree, appel.tokens_sortie
        return rep

    def _resumer_la_session(self, rep: Reponse, appel: Appel) -> None:
        ctx = self.ctx
        with self._op(rep, "Cassandra", "INSERT INTO sessions_par_application_jour (résumé réécrit)") as op:
            etat = sessions.lire(ctx.r, ctx.cles, appel.session_id)
            if etat:
                journal.resumer_session(ctx.db, appel.app_id, appel.session_id, instant_de(appel.session_id).date(),
                                        etat.get("objet") or None, int(etat["etapes"]), int(etat["tokens"]),
                                        argent.en_euros(etat["cout_micros"]), appel.instant)
                op.resultat = f"{etat['etapes']} étape(s), {argent.texte(etat['cout_micros'])} cumulés"

    def _tracer(self, d: Demande, rep: Reponse, instant: datetime, duree_ms: int) -> None:
        """Partie 2 : l'appel devient un span « llm » de la trace de la session, rattaché à `d.span_parent`."""
        with self._op(rep, "Cassandra", "INSERT INTO spans_par_session (span « llm » : appel_id, modèle, tokens, coût)") as op:
            s = traces.span_d_un_appel(d, rep, instant, duree_ms)
            traces.enregistrer(self.ctx, s)
            op.resultat = f"span {s.span_id} rattaché à " + (f"{d.span_parent}" if d.span_parent else "la racine de la trace")

    # --- sessions --------------------------------------------------------------------------------

    def ouvrir_session(self, cle: str, objet: str | None = None) -> uuid.UUID:
        """Ouvre une session d'agent pour l'application de la clé. Renvoie son identifiant (timeuuid)."""
        ctx = self.ctx
        profil, _ = consultation.profil_de_la_cle(ctx, empreinte_cle(cle))
        if profil.get("statut") != "active":
            raise PermissionError("clé inconnue ou révoquée")
        session_id = nouvel_identifiant()
        sessions.ouvrir(ctx.r, ctx.cles, session_id, profil["app_id"], profil["equipe_id"], objet, ctx.config.ttl_session)
        journal.resumer_session(ctx.db, profil["app_id"], session_id, instant_de(session_id).date(), objet, 0, 0,
                                Decimal(0), instant_de(session_id))
        return session_id
