"""Toutes les commandes Redis du projet, une fonction par opération métier.

Aucune de ces fonctions n'utilise KEYS ni SCAN : chaque lecture part d'un nom de clé connu ou
d'un index tenu par l'application.
"""
