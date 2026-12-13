"""API HTTP de la passerelle, compatible avec l'API Chat Completions d'OpenAI.

Une application existante se branche en changeant deux réglages de son client : l'adresse de base
(`http://127.0.0.1:8400/v1`) et la clé (une clé délivrée par Aiguilleur). Tout le reste passe par le
même traitement que la ligne de commande : clé, quota, budget, cache, routage, journal.

    format_openai.py   conversion requête → Demande, Reponse → réponse OpenAI, codes d'erreur
    serveur.py         application Starlette, servie par uvicorn (./aiguilleur serveur)
"""
