USE aiguilleur;
SELECT appel_id, modele_servi, statut, tokens_sortie, cout FROM appels_par_application_jour WHERE app_id = 'sql-copilote' AND jour = '2026-12-11' LIMIT 4;
SELECT app_id, erreur FROM appels_par_modele_jour WHERE modele_id = 'aquilon-moyen' AND jour = '2026-12-11' AND statut = 'erreur';
SELECT jour, app_id, modele_id, appels, cout FROM usage_par_equipe_mois WHERE equipe_id = 'donnees' AND mois = '2026-12' LIMIT 5;
SELECT modeles_autorises, preferences['tache'] AS tache, writetime(quota_par_minute) FROM applications WHERE app_id = 'sql-copilote';
exit
