-- Aiguilleur — 06. Traces d'agents (partie 2)
--
-- Une exécution d'agent est une session : ses étapes, ses appels de modèle et ses appels d'outils
-- sont des « spans », chacun rattaché à son parent. L'arbre se relit d'une seule partition et se
-- reconstruit côté client à partir de parent_id. Un span est écrit une fois, quand il se termine ;
-- les spans encore ouverts ne vivent que dans Redis (…:trace:<session>:ouverts).

-- Q14 Relire l'arbre complet d'une exécution d'agent, dans l'ordre où les spans ont commencé (E3).
--     K = session_id ; C = span_id (timeuuid de l'instant de début), du plus ancien au plus récent
--     Taille bornée par l'exécution elle-même : quelques dizaines à quelques centaines de spans.
CREATE TABLE IF NOT EXISTS spans_par_session (
    session_id timeuuid,
    span_id    timeuuid,
    parent_id  timeuuid,
    type       text,               -- 'agent' | 'etape' | 'llm' | 'outil'
    nom        text,
    acteur     text,
    statut     text,               -- 'ok' | 'erreur' | 'refuse'
    debut      timestamp,
    duree_ms   int,
    appel_id   timeuuid,           -- span 'llm' : l'appel correspondant dans appels_par_id
    modele     text,
    tokens     int,
    cout       decimal,
    erreur     text,
    attributs  map<text, text>,
    entree     text,               -- extrait, écrit avec USING TTL (comme le prompt d'un appel)
    sortie     text,               -- extrait, écrit avec USING TTL
    PRIMARY KEY ((session_id), span_id)
) WITH CLUSTERING ORDER BY (span_id ASC);

-- Q15 Appels d'un outil sur une journée, les plus récents d'abord : quel outil échoue, lequel est lent.
--     Copie partielle des spans 'outil', écrite en même temps que spans_par_session.
--     K = (outil, jour) ; C = span_id du plus récent au plus ancien
CREATE TABLE IF NOT EXISTS spans_par_outil_jour (
    outil      text,
    jour       date,
    span_id    timeuuid,
    session_id timeuuid,
    app_id     text,
    statut     text,
    duree_ms   int,
    erreur     text,
    PRIMARY KEY ((outil, jour), span_id)
) WITH CLUSTERING ORDER BY (span_id DESC);
