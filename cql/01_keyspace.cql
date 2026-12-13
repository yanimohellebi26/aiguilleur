-- Aiguilleur — 01. Keyspace
--
-- Un seul nœud en développement : SimpleStrategy avec un facteur de réplication de 1, comme au TP.
-- Sur le cluster à trois nœuds de l'étude d'architecture, le même schéma est créé avec
--   {'class': 'NetworkTopologyStrategy', 'datacenter1': 3}
-- (variable AIGUILLEUR_REPLICATION, voir README).

CREATE KEYSPACE IF NOT EXISTS aiguilleur
WITH replication = {'class': 'SimpleStrategy', 'replication_factor': 1};
