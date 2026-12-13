-- Aiguilleur — 03. Tables
--
-- Une table par besoin de lecture. Le nom dit la requête servie : « x_par_y » se lit avec y connu.
-- Chaque en-tête rappelle la requête métier, la clé de partitionnement (K), les colonnes de
-- clustering (C) et leur ordre de tri.

-- ============================================================================================
-- CATALOGUE
-- ============================================================================================

-- Q1  Lister les fournisseurs (quelques lignes ; lue en entier par l'administration seulement).
--     K = fournisseur_id
CREATE TABLE IF NOT EXISTS fournisseurs (
    fournisseur_id text,
    nom            text,
    region         text,
    statut         text,           -- 'actif' | 'retire'
    site           text,
    PRIMARY KEY (fournisseur_id)
);

-- Q2  Consulter la fiche d'un modèle par son identifiant (F1). Table de référence du catalogue.
--     K = modele_id
CREATE TABLE IF NOT EXISTS modeles (
    modele_id        text,
    fournisseur_id   text,
    nom              text,
    version          text,
    statut           text,            -- 'actif' | 'inactif'
    taches           set<text>,       -- tâches prises en charge : sans doublon, sans ordre
    fenetre_contexte int,             -- tokens
    sortie_max       int,             -- tokens
    qualite          int,             -- indice de 0 à 100 (fictif)
    tarif            frozen<tarif>,
    secours          list<text>,      -- modèles de repli, dans l'ordre où les essayer
    ajoute_le        timestamp,
    PRIMARY KEY (modele_id)
);

-- Q3  Lister les modèles d'un fournisseur (F2, et incident chez un fournisseur).
--     K = fournisseur_id ; C = modele_id
--     Copie partielle de « modeles » : toute modification de statut ou de tarif s'écrit deux fois.
CREATE TABLE IF NOT EXISTS modeles_par_fournisseur (
    fournisseur_id text,
    modele_id      text,
    nom            text,
    statut         text,
    taches         set<text>,
    tarif          frozen<tarif>,
    PRIMARY KEY ((fournisseur_id), modele_id)
);

-- ============================================================================================
-- ÉQUIPES, APPLICATIONS, CLÉS
-- ============================================================================================

-- Q4  Consulter une équipe et son budget mensuel (F8, F23).
--     K = equipe_id
CREATE TABLE IF NOT EXISTS equipes (
    equipe_id      text,
    nom            text,
    responsable    text,
    budget_mensuel decimal,           -- euros
    creee_le       timestamp,
    PRIMARY KEY (equipe_id)
);

-- Q5  Consulter et modifier le profil d'une application (F5).
--     K = app_id
CREATE TABLE IF NOT EXISTS applications (
    app_id            text,
    equipe_id         text,
    nom               text,
    type              text,             -- 'agent' | 'assistant' | 'rag' | 'lot'
    statut            text,             -- 'active' | 'supprimee'
    quota_par_minute  int,
    modeles_autorises set<text>,
    preferences       map<text, text>,  -- ex. {'modele_defaut': '…', 'cache': 'oui'}
    cles              set<text>,        -- empreintes des clés délivrées (quelques-unes par application)
    creee_le          timestamp,
    PRIMARY KEY (app_id)
);

-- Q6  Lister les applications d'une équipe (F5, F23).
--     K = equipe_id ; C = app_id
CREATE TABLE IF NOT EXISTS applications_par_equipe (
    equipe_id text,
    app_id    text,
    nom       text,
    type      text,
    statut    text,
    PRIMARY KEY ((equipe_id), app_id)
);

-- Q7  Retrouver l'application à partir de l'empreinte d'une clé d'API (F4, F6).
--     K = empreinte (SHA-256 de la clé ; la clé en clair n'est jamais stockée)
CREATE TABLE IF NOT EXISTS cles_api (
    empreinte   text,
    app_id      text,
    equipe_id   text,
    libelle     text,
    statut      text,                 -- 'active' | 'revoquee'
    creee_le    timestamp,
    revoquee_le timestamp,
    PRIMARY KEY (empreinte)
);

-- ============================================================================================
-- JOURNAL DES APPELS
-- ============================================================================================

-- Q8  Retrouver un appel précis pour un diagnostic (F18). Seule table à porter le détail :
--     paramètres, essais successifs, message d'erreur, texte du prompt et de la réponse.
--     Le texte est écrit avec une durée de vie (F19) ; le reste de la ligne est conservé.
--     K = appel_id (timeuuid : identifiant unique qui contient l'instant de l'appel)
CREATE TABLE IF NOT EXISTS appels_par_id (
    appel_id          timeuuid,
    app_id            text,
    equipe_id         text,
    session_id        timeuuid,
    etape             int,
    tache             text,
    modele_demande    text,
    modele_servi      text,
    fournisseur_id    text,
    statut            text,            -- 'en_cours' | 'ok' | 'cache' | 'erreur' | 'interrompu'
    tokens_entree     int,
    tokens_sortie     int,
    cout              decimal,         -- euros, figé à l'instant de l'appel
    cout_estime       decimal,         -- montant réservé sur le budget avant l'appel
    latence_ms        int,             -- durée chez le fournisseur
    empreinte_requete text,
    parametres        map<text, text>,
    essais            list<text>,      -- modèles essayés, dans l'ordre (repli)
    erreur            text,
    prompt            text,            -- écrit avec USING TTL
    reponse           text,            -- écrit avec USING TTL
    PRIMARY KEY (appel_id)
);

-- Q9  Derniers appels d'une application, appels d'une journée (F17).
--     K = (app_id, jour) : une partition par application et par jour (découpage temporel)
--     C = appel_id, du plus récent au plus ancien
CREATE TABLE IF NOT EXISTS appels_par_application_jour (
    app_id        text,
    jour          date,
    appel_id      timeuuid,
    session_id    timeuuid,
    modele_servi  text,
    statut        text,
    tokens_entree int,
    tokens_sortie int,
    cout          decimal,
    latence_ms    int,
    PRIMARY KEY ((app_id, jour), appel_id)
) WITH CLUSTERING ORDER BY (appel_id DESC);

-- Q10 Appels d'un modèle sur une journée, regroupés par statut ; les erreurs d'abord isolables
--     d'un seul intervalle (F17, diagnostic d'incident).
--     K = (modele_id, jour) ; C = statut, puis appel_id du plus récent au plus ancien
CREATE TABLE IF NOT EXISTS appels_par_modele_jour (
    modele_id     text,
    jour          date,
    statut        text,
    appel_id      timeuuid,
    app_id        text,
    tokens_entree int,
    tokens_sortie int,
    cout          decimal,
    latence_ms    int,
    erreur        text,
    PRIMARY KEY ((modele_id, jour), statut, appel_id)
) WITH CLUSTERING ORDER BY (statut ASC, appel_id DESC);

-- Q11 Relire dans l'ordre les étapes d'une session d'agent (F20).
--     K = session_id ; C = appel_id, dans l'ordre chronologique
CREATE TABLE IF NOT EXISTS appels_par_session (
    session_id    timeuuid,
    appel_id      timeuuid,
    etape         int,
    acteur        text,                -- rôle de l'agent qui parle, s'il y en a plusieurs
    modele_servi  text,
    statut        text,
    tokens_entree int,
    tokens_sortie int,
    cout          decimal,
    latence_ms    int,
    PRIMARY KEY ((session_id), appel_id)
) WITH CLUSTERING ORDER BY (appel_id ASC);

-- Q12 Lister les sessions d'une application pour une journée, la plus récente en tête (F20, F21).
--     La ligne est un résumé, réécrit à chaque étape de la session.
--     K = (app_id, jour) ; C = session_id (timeuuid), du plus récent au plus ancien
CREATE TABLE IF NOT EXISTS sessions_par_application_jour (
    app_id        text,
    jour          date,
    session_id    timeuuid,
    objet         text,
    etapes        int,
    tokens        bigint,
    cout          decimal,
    dernier_appel timestamp,
    PRIMARY KEY ((app_id, jour), session_id)
) WITH CLUSTERING ORDER BY (session_id DESC);

-- ============================================================================================
-- COÛTS ET USAGE
-- ============================================================================================

-- Q13 Dépense et volume d'une équipe sur un mois, détaillés par jour, application et modèle (F23).
--     Totaux consolidés à partir du journal : la consolidation recalcule une journée entière et
--     la réécrit, elle peut donc être rejouée sans dégât.
--     K = (equipe_id, mois) ; C = jour (récent d'abord), app_id, modele_id
CREATE TABLE IF NOT EXISTS usage_par_equipe_mois (
    equipe_id     text,
    mois          text,               -- 'AAAA-MM'
    jour          date,
    app_id        text,
    modele_id     text,
    appels        int,
    appels_cache  int,
    erreurs       int,
    tokens_entree bigint,
    tokens_sortie bigint,
    cout          decimal,
    duree_totale  bigint,             -- millisecondes cumulées chez les fournisseurs
    PRIMARY KEY ((equipe_id, mois), jour, app_id, modele_id)
) WITH CLUSTERING ORDER BY (jour DESC, app_id ASC, modele_id ASC);
