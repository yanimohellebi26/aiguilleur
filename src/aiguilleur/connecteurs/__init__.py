"""Connecteurs vers de vrais fournisseurs de LLM.

Ils ont la même interface que les fournisseurs simulés (`appeler(m, prompt, …) -> ResultatFournisseur`,
`ErreurFournisseur` en cas d'échec) : la passerelle ne sait pas qui elle appelle, elle note seulement si
la durée est simulée ou mesurée.

    http.py      deux protocoles : Chat Completions (OpenAI et les API compatibles : Mistral, Groq,
                 DeepSeek, OpenRouter, Gemini) et Messages (Anthropic)
    registre.py  lecture du fichier de réglages, inscription au catalogue, choix simulé ou réel par
                 fournisseur

Rien n'est appelé tant que `AIGUILLEUR_CONNECTEURS` ne désigne pas un fichier de réglages, et un
fournisseur dont la clé manque échoue proprement (« clé absente ») : la passerelle passe alors au
modèle de secours suivant.
"""
