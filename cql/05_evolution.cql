-- Aiguilleur — 05. Évolution du schéma
--
-- Besoin apparu après coup : étiqueter les applications (F5). Une colonne s'ajoute sans réécrire
-- les lignes existantes ; elles la voient simplement vide.

ALTER TABLE applications ADD etiquettes set<text>;
