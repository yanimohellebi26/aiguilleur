-- Aiguilleur — 02. Type défini par l'utilisateur
--
-- Un tarif est un tout : les deux prix changent ensemble, jamais l'un sans l'autre.
-- Il est donc déclaré « frozen » dans les tables : la valeur se remplace en bloc, ce qui interdit
-- par construction un tarif à moitié mis à jour.

CREATE TYPE IF NOT EXISTS tarif (
    prix_entree decimal,   -- euros par million de tokens lus
    prix_sortie decimal,   -- euros par million de tokens produits
    devise      text
);
