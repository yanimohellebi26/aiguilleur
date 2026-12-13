"""Logique métier : chaque fonction de ce paquet fait travailler Cassandra et Redis ensemble.

    consultation      lectures : Redis d'abord, Cassandra en repli (Cache-Aside)
    passerelle        traitement d'un appel, du contrôle de la clé à la consignation
    administration    modifications : Cassandra d'abord (référence), Redis ensuite
    consolidation     totaux d'usage calculés à partir du journal
    synchronisation   initialisation de Redis, détection et réparation des écarts
"""


class ArretSimule(Exception):
    """Arrêt brutal provoqué volontairement, pour étudier une interruption entre deux opérations."""
