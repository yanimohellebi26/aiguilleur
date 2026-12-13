"""Interface de démonstration d'Aiguilleur (Streamlit).

    ./aiguilleur interface
    (ou : streamlit run interface/app.py, ou : python interface/app.py)

Elle montre le fonctionnement, elle ne décide rien : les écrans (ecrans.py) appellent les fonctions
du paquet aiguilleur, les mêmes que la ligne de commande et les notebooks.
"""

import os
import sys
from pathlib import Path

LANCEE_PAR_STREAMLIT = "streamlit" in sys.modules      # faux pour « python interface/app.py »

import streamlit as st  # noqa: E402

APPLICATION = Path(__file__).resolve()
PROJET = APPLICATION.parents[1]
VENV = PROJET / ".venv"
PYTHON_DU_PROJET = VENV / "bin" / "python"


def relancer(python: Path | str, *options: str) -> None:
    """Remplace le processus courant par « streamlit run app.py » sous ce Python, depuis le dossier du
    projet (Streamlit y lit .streamlit/config.toml)."""
    os.chdir(PROJET)
    os.execv(python, [str(python), "-m", "streamlit", "run", str(APPLICATION), *options])


if not LANCEE_PAR_STREAMLIT:                    # « python interface/app.py » : on démarre le serveur
    relancer(PYTHON_DU_PROJET if PYTHON_DU_PROJET.exists() else sys.executable)

st.set_page_config(page_title="Aiguilleur", layout="wide", page_icon=str(APPLICATION.parent / "static" / "aiguille.svg"))


def secrets_vers_environnement() -> None:
    """Hébergé (Streamlit Community Cloud), la configuration arrive par les secrets de l'application : on recopie
    les clés AIGUILLEUR_* dans l'environnement, où la configuration les lit. En local, sans secrets.toml, rien."""
    try:
        for cle, valeur in st.secrets.items():
            if cle.startswith("AIGUILLEUR_") and isinstance(valeur, (str, int, float, bool)):
                os.environ.setdefault(cle, str(valeur))
    except Exception:                           # pas de fichier de secrets : configuration par .env ou par défaut
        pass


secrets_vers_environnement()

try:
    import ecrans  # noqa: E402  (après set_page_config)
except ModuleNotFoundError as erreur:
    # « streamlit run » d'un autre environnement (conda, système) : sans cassandra-driver ni redis.
    # On relance le même serveur avec le Python du projet ; la page ouverte se reconnecte d'elle-même.
    if PYTHON_DU_PROJET.exists() and Path(sys.prefix).resolve() != VENV.resolve():
        relancer(PYTHON_DU_PROJET, "--server.port", str(st.get_option("server.port")), "--server.headless", "true")
    st.error(f"Le Python qui exécute Streamlit n'a pas les dépendances du projet (module manquant : {erreur.name}).")
    st.markdown("Créez l'environnement du projet (`python3 -m venv .venv && .venv/bin/pip install -r "
                "requirements.txt`), puis lancez `./aiguilleur interface`.")
    st.stop()

try:
    ecrans.contexte()
except Exception as erreur:          # bases arrêtées : on le dit au lieu d'afficher une pile d'appels
    st.error(f"Connexion impossible aux bases : {erreur}")
    st.markdown("Démarrez Redis (`scripts/services.sh demarrer`) et Cassandra, puis rechargez la page.")
    st.stop()

import style  # noqa: E402

page = st.navigation({
    "Passerelle": [
        st.Page(ecrans.accueil, title="Vue d'ensemble", url_path="accueil", default=True),
        st.Page(ecrans.console, title="Console d'appel", url_path="console"),
        st.Page(ecrans.laboratoire, title="Laboratoire", url_path="laboratoire"),
    ],
    "Exploitation": [
        st.Page(ecrans.trafic, title="Trafic en direct", url_path="trafic"),
        st.Page(ecrans.historique, title="Historique et coûts", url_path="historique"),
        st.Page(ecrans.catalogue, title="Catalogue et classements", url_path="catalogue"),
    ],
    "Agents et charge": [
        st.Page(ecrans.traces_d_agents, title="Traces d'agents", url_path="traces"),
        st.Page(ecrans.essais_de_charge, title="Essais de charge", url_path="charge"),
    ],
})

config = ecrans.contexte().config
with st.sidebar:
    st.caption(f"Cassandra {config.cassandra_hotes[0]}:{config.cassandra_port}, keyspace {config.keyspace}  \n"
               f"Redis {config.redis_hote}:{config.redis_port}, base {config.redis_base}")

style.appliquer()
page.run()
