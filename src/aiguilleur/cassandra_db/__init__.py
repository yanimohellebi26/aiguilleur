"""Tout le CQL du projet, une fonction Python par requête.

Chaque module place ses requêtes en constantes, en tête de fichier : on lit d'abord le CQL, puis
les fonctions qui l'exécutent. Aucune requête métier n'utilise ALLOW FILTERING.
"""

from datetime import date

from cassandra.util import Date


def en_date(valeur) -> date:
    """Le pilote rend les colonnes `date` dans son propre type ; on revient à datetime.date."""
    return valeur.date() if isinstance(valeur, Date) else valeur
