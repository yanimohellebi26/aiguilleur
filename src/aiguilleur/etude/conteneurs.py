"""Conteneurs jetables de l'étude d'architecture distribuée.

L'étude a besoin de ce que le projet n'a pas au quotidien : plusieurs nœuds Cassandra, des réplicas
Redis, des Sentinels, un Redis Cluster. Ils sont créés ici le temps d'une démonstration, sur un réseau
Docker à part, puis supprimés. Rien de tout cela ne touche au Cassandra local ni au Redis du projet.

- Chaque conteneur reçoit une adresse fixe : sous Linux, l'hôte joint directement le réseau du pont
  Docker, le programme Python s'adresse donc aux conteneurs par leur adresse, sans publier de port.
- Aucun fichier n'est monté : un Docker installé par snap ne lit pas hors du dossier personnel. Les
  réglages passent par la ligne de commande ou par des variables d'environnement.
- Tout ce qui est créé porte l'étiquette `aiguilleur.etude`, ce qui permet de tout retirer d'un coup.
"""

from __future__ import annotations

import socket
import subprocess
import time

RESEAU = "aiguilleur-etude"
SOUS_RESEAU = "172.30.57.0/24"
ETIQUETTE = "aiguilleur.etude=1"
IMAGE_CASSANDRA = "cassandra:5.0"
IMAGE_REDIS = "redis:8.0.0"                    # la même que celle du projet


class DockerIndisponible(RuntimeError):
    pass


def docker(*arguments: str, verifier: bool = True, delai: float = 180) -> str:
    """Lance une commande docker et renvoie sa sortie."""
    try:
        resultat = subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=delai)
    except FileNotFoundError as erreur:
        raise DockerIndisponible("la commande docker est introuvable") from erreur
    if verifier and resultat.returncode != 0:
        raise RuntimeError(f"docker {' '.join(arguments[:3])}… : {resultat.stderr.strip()[:300]}")
    return resultat.stdout.strip()


def nom_complet(nom: str) -> str:
    return f"aiguilleur-etude-{nom}"


def adresse(dernier_octet: int) -> str:
    return SOUS_RESEAU.rsplit(".", 1)[0] + f".{dernier_octet}"


def creer_reseau() -> None:
    if RESEAU not in docker("network", "ls", "--format", "{{.Name}}").split():
        docker("network", "create", "--subnet", SOUS_RESEAU, "--label", ETIQUETTE, RESEAU)


def lancer(nom: str, image: str, ip: str, commande: tuple[str, ...] = (), environnement: dict[str, str] | None = None,
           memoire: str | None = None) -> None:
    """Crée et démarre un conteneur ; s'il existe déjà sous ce nom, il est remplacé."""
    creer_reseau()
    docker("rm", "-f", "-v", nom_complet(nom), verifier=False)
    options = ["--detach", "--name", nom_complet(nom), "--hostname", nom, "--network", RESEAU, "--ip", ip,
               "--label", ETIQUETTE]
    for variable, valeur in (environnement or {}).items():
        options += ["--env", f"{variable}={valeur}"]
    if memoire:
        options += ["--memory", memoire]
    docker("run", *options, image, *commande)


def arreter(nom: str, delai: int = 30) -> None:
    """Arrêt propre : le processus reçoit SIGTERM et a le temps de prévenir ses pairs."""
    docker("stop", "--time", str(delai), nom_complet(nom))


def tuer(nom: str) -> None:
    """Arrêt brutal : SIGKILL, le processus n'exécute plus une seule instruction."""
    docker("kill", nom_complet(nom))


def demarrer(nom: str) -> None:
    docker("start", nom_complet(nom))


def figer(nom: str) -> None:
    """Suspend tous les processus du conteneur : il ne répond plus, mais ses connexions restent ouvertes."""
    docker("pause", nom_complet(nom))


def reprendre(nom: str) -> None:
    docker("unpause", nom_complet(nom))


def couper_du_reseau(nom: str) -> None:
    """Retire le conteneur du réseau : plus aucun octet ne lui parvient, contrairement à un conteneur figé."""
    docker("network", "disconnect", RESEAU, nom_complet(nom))


def rendre_le_reseau(nom: str, ip: str) -> None:
    docker("network", "connect", "--ip", ip, RESEAU, nom_complet(nom))


def executer_dans(nom: str, *commande: str, verifier: bool = True) -> str:
    return docker("exec", nom_complet(nom), *commande, verifier=verifier)


def en_marche(nom: str) -> bool:
    etat = docker("inspect", "--format", "{{.State.Running}}", nom_complet(nom), verifier=False)
    return etat == "true"


def existants() -> list[str]:
    noms = docker("ps", "--all", "--filter", f"label={ETIQUETTE}", "--format", "{{.Names}}")
    return sorted(noms.split())


def supprimer(*noms: str) -> None:
    for nom in noms:
        docker("rm", "-f", "-v", nom_complet(nom), verifier=False)


def tout_supprimer() -> int:
    """Retire tous les conteneurs de l'étude, leurs volumes et le réseau. Renvoie le nombre de conteneurs retirés."""
    noms = existants()
    for nom in noms:
        docker("rm", "-f", "-v", nom, verifier=False)
    docker("network", "rm", RESEAU, verifier=False)
    return len(noms)


def port_ouvert(ip: str, port: int, delai: float = 0.5) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=delai):
            return True
    except OSError:
        return False


def attendre(condition, delai: float, pas: float = 0.5, quoi: str = "la condition") -> float:
    """Attend que `condition()` soit vraie. Renvoie le temps attendu en secondes, ou lève TimeoutError."""
    debut = time.monotonic()
    while True:
        try:
            if condition():
                return time.monotonic() - debut
        except Exception:                      # le service n'est pas encore prêt : on réessaie
            pass
        if time.monotonic() - debut > delai:
            raise TimeoutError(f"{quoi} : toujours pas après {delai:.0f} s")
        time.sleep(pas)
