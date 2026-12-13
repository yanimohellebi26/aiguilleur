export AIGUILLEUR_CONNECTEURS=config/connecteurs.demo.toml
./aiguilleur appel --modele local-chat --temperature 0.7
export AIGUILLEUR_CLE_LOCAL=cle-locale-de-demonstration
./aiguilleur appel --modele local-chat --temperature 0.7 --texte
./aiguilleur appel --modele local-messages --temperature 0.7 --sans-trace --texte
