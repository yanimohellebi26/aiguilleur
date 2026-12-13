-- Aiguilleur — 04. Index secondaire
--
-- Besoin : « les appels en erreur de l'application A le jour J » (diagnostic, F17).
-- La requête fixe déjà la partition (app_id, jour) : l'index n'est consulté que dans cette
-- partition, sur un seul nœud. C'est le cas d'emploi raisonnable d'un index secondaire ; utilisé
-- sans la clé de partition, il obligerait à interroger tous les nœuds.

CREATE INDEX IF NOT EXISTS appels_application_statut
ON appels_par_application_jour (statut);
