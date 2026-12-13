"""Aiguilleur — passerelle LLM : contrôle, cache et journal des appels sur Cassandra et Redis.

Organisation du paquet :

    config, connexions   paramètres lus dans l'environnement, ouverture des deux connexions
    domaine, argent      objets métier, calculs de coût
    cassandra_db/        tout le CQL, une fonction par requête
    redis_db/            toutes les commandes Redis, une fonction par opération
    services/            logique métier qui fait travailler les deux bases ensemble
    simulation/          fournisseurs de LLM simulés, générateur du jeu de données
    cli                  ligne de commande (./aiguilleur …)
"""

__version__ = "1.0.0"
