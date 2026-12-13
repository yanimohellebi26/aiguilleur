#!/usr/bin/env python3
"""capture : lance une commande dans un pseudo-terminal et enregistre une image de ce qui s'affiche.

    outils/capture "Titre de la capture" -- commande arg1 arg2 ...
    outils/capture "Session Redis" -- redis-cli -p 6380        (interactif : quitter pour terminer)
    outils/capture "Session libre"                             (ouvre un shell ; exit pour terminer)
    outils/capture -g 02_schema "Création des tables" -- ...   (range la capture dans captures/02_schema/)
    outils/capture --saisie requetes.cql "Requêtes" -- cqlsh   (tape les lignes du fichier à chaque invite)

L'image reproduit un terminal GNOME d'Ubuntu (profil par défaut) : fond aubergine, police Ubuntu Mono,
palette GNOME, invite de bash avec l'environnement conda. Elle commence par l'invite et la commande
tapée, et finit par l'invite suivante, comme une capture d'écran de la fenêtre.

Chaque appel produit, dans le dossier captures/ :
    NNN_titre.png   image de la session (plusieurs fichiers _p1, _p2... si elle est longue)
    NNN_titre.txt   le même contenu en texte brut
et ajoute une ligne à captures/INDEX.md.

Outil générique : il ne contient rien de propre au projet. Voir outils/LISEZMOI.md.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import getpass
import os
import pty
import re
import select
import shlex
import socket
import struct
import subprocess
import sys
import termios
import time
import tty
import unicodedata
from pathlib import Path

import pyte
import pyte.graphics
from PIL import Image, ImageDraw, ImageFont

# pyte ne retient pas le texte atténué (SGR 2) : on le range dans l'attribut « clignotant », inutilisé ici,
# pour le dessiner à demi-intensité comme le fait le terminal GNOME.
pyte.graphics.TEXT[2] = "+blink"
pyte.graphics.TEXT[22] = "-bold"

RACINE = Path(__file__).resolve().parent.parent

POLICES = [
    ("/usr/share/fonts/truetype/ubuntu/UbuntuMono[wght].ttf",
     "/usr/share/fonts/truetype/ubuntu/UbuntuMono[wght].ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
    ("/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
     "/usr/share/fonts/truetype/noto/NotoSansMono-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"),
]

NOMS_COULEURS = ["black", "red", "green", "brown", "blue", "magenta", "cyan", "white"]

THEMES = {
    "ubuntu": {     # terminal GNOME, profil par défaut d'Ubuntu : fond aubergine, palette « GNOME »
        "fond": "#300a24", "texte": "#ffffff", "curseur": "#ffffff",
        "normales": ["#171421", "#c01c28", "#26a269", "#a2734c", "#12488b", "#a347ba", "#2aa1b3", "#d0cfcc"],
        "vives": ["#5e5c64", "#f66151", "#33da7a", "#e9ad0c", "#2a7bde", "#c061cb", "#33c7de", "#ffffff"],
    },
    "sombre": {
        "fond": "#1e1e1e", "texte": "#d4d4d4", "bandeau": "#2d2d2d", "bandeau_texte": "#c8c8c8",
        "normales": ["#000000", "#cd3131", "#0dbc79", "#e5e510", "#2472c8", "#bc3fbc", "#11a8cd", "#e5e5e5"],
        "vives": ["#666666", "#f14c4c", "#23d18b", "#f5f543", "#3b8eea", "#d670d6", "#29b8db", "#ffffff"],
    },
    "clair": {
        "fond": "#ffffff", "texte": "#1f2328", "bandeau": "#ececec", "bandeau_texte": "#444444",
        "normales": ["#000000", "#c72e2e", "#107c10", "#8a6d00", "#0451a5", "#a626a4", "#0b7285", "#6e6e6e"],
        "vives": ["#555555", "#e03131", "#2b8a3e", "#a07a00", "#1c7ed6", "#be4bdb", "#1098ad", "#9a9a9a"],
    },
}


# --------------------------------------------------------------------------- exécution

def ecrire_tout(fd: int, donnees: bytes) -> None:
    while donnees:
        try:
            n = os.write(fd, donnees)
        except OSError:
            return
        donnees = donnees[n:]


ANSI = re.compile(rb"\x1b(\[[0-9;?]*[ -/]*[@-~]|\][^\x07]*\x07|[@-Z\\-_])")
INVITE = re.compile(r"(> |\$ |# |\.\.\. )$")


def executer(argv: list[str], colonnes: int, lignes: int, sur_octets, a_taper: list[str] | None = None,
             invite: re.Pattern = INVITE) -> int:
    """Lance argv dans un pseudo-terminal, relaie le clavier et l'affichage, renvoie le code retour.

    Avec `a_taper`, l'entrée standard est ignorée : chaque ligne est tapée quand le programme affiche
    son invite (cqlsh:aiguilleur> , 127.0.0.1:6379> …), comme le ferait quelqu'un au clavier.
    """
    pid, maitre = pty.fork()
    if pid == 0:  # processus enfant : il voit un vrai terminal de la taille demandée
        try:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", lignes, colonnes, 0, 0))
        except OSError:
            pass
        os.environ["COLUMNS"] = str(colonnes)
        os.environ["LINES"] = str(lignes)
        os.environ.setdefault("TERM", "xterm-256color")
        try:
            os.execvp(argv[0], argv)
        except OSError as erreur:
            os.write(2, f"capture : impossible de lancer « {argv[0]} » : {erreur.strerror}\r\n".encode())
            os._exit(127)

    entree = sys.stdin.fileno()
    entree_terminal = os.isatty(entree) and a_taper is None
    reglages = None
    if entree_terminal:
        reglages = termios.tcgetattr(entree)
        tty.setraw(entree)
    surveilles = [maitre] if a_taper is not None else [maitre, entree]
    restantes = list(a_taper or [])
    fin_de_sortie, dernier_octet, eof_envoye = b"", time.monotonic(), False
    try:
        while True:
            try:
                prets, _, _ = select.select(surveilles, [], [], 0.05)
            except InterruptedError:
                continue
            if a_taper is not None and maitre not in prets:
                calme = time.monotonic() - dernier_octet
                texte = ANSI.sub(b"", fin_de_sortie).decode("utf-8", "replace").replace("\r", "")
                if restantes and calme > 0.15 and (invite.search(texte) or calme > 8):
                    ecrire_tout(maitre, restantes.pop(0).encode() + b"\r")
                    fin_de_sortie = b""
                elif not restantes and calme > 6 and not eof_envoye:
                    ecrire_tout(maitre, b"\x04")          # le programme ne s'est pas arrêté de lui-même
                    eof_envoye = True
            if maitre in prets:
                try:
                    donnees = os.read(maitre, 65536)
                except OSError:
                    donnees = b""
                if not donnees:
                    break
                sur_octets(donnees)
                fin_de_sortie = (fin_de_sortie + donnees)[-400:]
                dernier_octet = time.monotonic()
            if entree in prets:
                try:
                    saisie = os.read(entree, 4096)
                except OSError:
                    saisie = b""
                if saisie:
                    if not entree_terminal:  # entrée fournie par un tube : Entrée vaut retour chariot
                        saisie = saisie.replace(b"\n", b"\r")
                    ecrire_tout(maitre, saisie)
                else:  # fin de l'entrée
                    surveilles.remove(entree)
                    if not entree_terminal:
                        ecrire_tout(maitre, b"\x04")
    finally:
        if reglages is not None:
            termios.tcsetattr(entree, termios.TCSADRAIN, reglages)
        try:
            os.close(maitre)
        except OSError:
            pass
    _, statut = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(statut)


# --------------------------------------------------------------------------- lecture de l'écran

def lignes_de_l_ecran(ecran: pyte.HistoryScreen) -> list:
    lignes = list(ecran.history.top) + [ecran.buffer[y] for y in range(ecran.lines)]
    defaut = ecran.default_char

    def vide(ligne) -> bool:
        return all(ligne[x].data in (" ", "") and ligne[x].bg == defaut.bg and not ligne[x].reverse
                   for x in range(ecran.columns))

    while lignes and vide(lignes[-1]):
        lignes.pop()
    return lignes


def texte_brut(lignes: list, colonnes: int) -> str:
    return "\n".join("".join(l[x].data for x in range(colonnes)).rstrip() for l in lignes) + "\n"


# --------------------------------------------------------------------------- dessin

def charger_polices(taille: int):
    for normale, grasse in POLICES:
        if os.path.exists(normale):
            polices = (ImageFont.truetype(normale, taille),
                       ImageFont.truetype(grasse if os.path.exists(grasse) else normale, taille))
            if normale == grasse:                       # police variable : on choisit la graisse
                try:
                    polices[0].set_variation_by_name("Regular")
                    polices[1].set_variation_by_name("Bold")
                except (OSError, ValueError):
                    pass
            return polices
    police = ImageFont.load_default()
    return police, police


def charger_secours(taille: int):
    """Police de repli pour les caractères absents d'Ubuntu Mono (→, ✓…), comme le fait fontconfig."""
    for normale, grasse in POLICES[1:]:
        if os.path.exists(normale):
            return (ImageFont.truetype(normale, taille),
                    ImageFont.truetype(grasse if os.path.exists(grasse) else normale, taille))
    return None


class Glyphes:
    """Dit si la police a un dessin pour un caractère : sinon Pillow rend le glyphe .notdef (un carré)."""

    def __init__(self, police):
        self.police, self.connus = police, {}
        self.carre = self.empreinte("\ue000")        # zone privée : jamais dessinée par Ubuntu Mono

    def empreinte(self, c: str):
        masque = self.police.getmask(c)
        return masque.size, bytes(masque)

    def __contains__(self, c: str) -> bool:
        if c not in self.connus:
            self.connus[c] = c.isascii() or self.empreinte(c) != self.carre
        return self.connus[c]


def invite_du_shell() -> list[tuple[str, str]]:
    """L'invite de bash telle que l'affiche le terminal : (base) utilisateur@machine:dossier$ ."""
    dossier, maison = os.path.realpath(os.getcwd()), Path.home()
    court, meilleure = dossier, ""
    for entree in [maison, *maison.iterdir()]:          # ~/M2 peut être un lien vers un autre disque
        cible = os.path.realpath(entree)
        if (dossier == cible or dossier.startswith(cible + os.sep)) and len(cible) > len(meilleure):
            court = "~" + ("" if entree == maison else "/" + entree.name) + dossier[len(cible):]
            meilleure = cible
    conda = os.environ.get("CONDA_PROMPT_MODIFIER", "")
    return [(conda, ""), (f"{getpass.getuser()}@{socket.gethostname().split('.')[0]}", "vert"), (":", ""),
            (court, "bleu"), ("$ ", "")]


def sequences_de_l_invite() -> str:
    codes = {"": "", "vert": "\x1b[01;32m", "bleu": "\x1b[01;34m"}
    return "".join(f"{codes[c]}{t}\x1b[00m" if c else t for t, c in invite_du_shell())


def couleur(nom: str, theme: dict, defaut: str) -> str:
    if nom == "default":
        return defaut
    if nom in NOMS_COULEURS:
        return theme["normales"][NOMS_COULEURS.index(nom)]
    if nom.startswith("bright") and nom[6:] in NOMS_COULEURS:
        return theme["vives"][NOMS_COULEURS.index(nom[6:])]
    if re.fullmatch(r"[0-9a-fA-F]{6}", nom):
        return "#" + nom
    return defaut


def dessiner(lignes: list, colonnes: int, titre: str, infos: str, theme: dict, echelle: int,
             curseur: tuple[int, int] | None = None) -> Image.Image:
    """Une cellule par caractère, comme le terminal GNOME (Ubuntu Mono 18 px, cellule de 10 × 22 px)."""
    normale, grasse = charger_polices(18 * echelle)
    secours = charger_secours(18 * echelle)
    presents = Glyphes(normale)
    largeur_car = round(normale.getlength("M"))
    montee, descente = normale.getmetrics()
    hauteur_ligne = 22 * echelle
    haut = (hauteur_ligne - montee - descente) // 2
    marge_x, marge_y = 10 * echelle, 6 * echelle

    largeur = 2 * marge_x + colonnes * largeur_car
    hauteur = 2 * marge_y + max(1, len(lignes)) * hauteur_ligne
    image = Image.new("RGB", (largeur, hauteur), theme["fond"])
    trait = ImageDraw.Draw(image)
    y = marge_y
    for ligne in lignes:
        for x in range(colonnes):
            car = ligne[x]
            if car.data == "":  # seconde moitié d'un caractère large
                continue
            encre = couleur(car.fg, theme, theme["texte"])
            papier = couleur(car.bg, theme, theme["fond"])
            if car.reverse:
                encre, papier = papier, encre
            if car.blink and encre.startswith("#") and papier.startswith("#"):    # texte atténué (SGR 2)
                encre = "#" + "".join(f"{(int(encre[i:i + 2], 16) + int(papier[i:i + 2], 16)) // 2:02x}"
                                      for i in (1, 3, 5))
            px = marge_x + x * largeur_car
            if papier != theme["fond"]:
                trait.rectangle([px, y, px + largeur_car, y + hauteur_ligne], fill=papier)
            if car.data != " ":
                police = grasse if car.bold else normale
                if secours and car.data[0] not in presents:
                    police = secours[1] if car.bold else secours[0]
                trait.text((px, y + haut), car.data, font=police, fill=encre)
            if car.underscore:
                trait.line([px, y + haut + montee + echelle, px + largeur_car, y + haut + montee + echelle],
                           fill=encre, width=echelle)
        y += hauteur_ligne
    if curseur is not None:                     # curseur bloc, fenêtre au repos : un simple contour
        ligne, colonne = curseur
        px, py = marge_x + colonne * largeur_car, marge_y + ligne * hauteur_ligne
        trait.rectangle([px, py, px + largeur_car, py + hauteur_ligne - echelle], outline=theme.get("curseur", "#ffffff"),
                        width=echelle)
    return image


# --------------------------------------------------------------------------- vraie capture d'écran (X11)

def capture_fenetre_active(destination: Path) -> str | None:
    """Photographie la fenêtre active avec ImageMagick. Renvoie un message d'erreur, ou None si tout va bien."""
    if not os.environ.get("DISPLAY"):
        return "pas de session graphique X11 (DISPLAY absent)"
    try:
        sortie = subprocess.run(["xprop", "-root", "_NET_ACTIVE_WINDOW"],
                                capture_output=True, text=True, timeout=5).stdout
        trouve = re.search(r"window id # (0x[0-9a-fA-F]+)", sortie)
        if not trouve or int(trouve.group(1), 16) == 0:
            return "fenêtre active introuvable"
        time.sleep(0.4)  # laisse le terminal finir d'afficher
        subprocess.run(["import", "-window", trouve.group(1), str(destination)],
                       check=True, capture_output=True, timeout=20)
    except FileNotFoundError as erreur:
        return f"outil manquant : {erreur.filename}"
    except (subprocess.SubprocessError, OSError) as erreur:
        return f"échec de la capture : {erreur}"
    return None


# --------------------------------------------------------------------------- fichiers

def slug(titre: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", titre).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")[:50] or "capture"


def prochain_numero(dossier: Path) -> int:
    numeros = [int(m.group(1)) for f in dossier.iterdir() if (m := re.match(r"(\d{3})_", f.name))]
    return max(numeros, default=0) + 1


def ajouter_a_l_index(dossier: Path, ligne: str) -> None:
    index = dossier / "INDEX.md"
    if not index.exists():
        index.write_text("# Captures\n\n"
                         "| N° | Date | Titre | Commande | Durée | Code | Fichiers |\n"
                         "|---|---|---|---|---|---|---|\n", encoding="utf-8")
    with index.open("a", encoding="utf-8") as f:
        f.write(ligne + "\n")


# --------------------------------------------------------------------------- programme

def main() -> int:
    analyseur = argparse.ArgumentParser(
        prog="capture",
        description="Lance une commande dans un pseudo-terminal et enregistre une image de la session.",
        epilog='Exemple : outils/capture "Version de Redis" -- redis-cli -p 6380 INFO server')
    analyseur.add_argument("titre", help="titre affiché dans le bandeau et utilisé pour nommer les fichiers")
    analyseur.add_argument("commande", nargs=argparse.REMAINDER,
                           help="la commande, après « -- » ; sans commande, ouvre un shell")
    analyseur.add_argument("--dossier", type=Path, default=RACINE / "captures", help="dossier de sortie")
    analyseur.add_argument("-g", "--groupe", default="", help="sous-dossier de captures/ (ex. 02_schema)")
    analyseur.add_argument("--colonnes", type=int, default=100, help="largeur du terminal (défaut : 100)")
    analyseur.add_argument("--lignes", type=int, default=50, help="lignes par image (défaut : 50)")
    analyseur.add_argument("--clair", action="store_true", help="fond blanc, pour l'impression")
    analyseur.add_argument("--saisie", type=Path, help="fichier dont chaque ligne est tapée à l'invite du programme")
    analyseur.add_argument("--invite", help="expression régulière de l'invite du programme (défaut : > , $ , # , ... )")
    analyseur.add_argument("--depuis", help="cadrer l'image à partir de la première ligne contenant ce texte")
    analyseur.add_argument("--echelle", type=int, default=2, choices=[1, 2, 3], help="finesse de l'image (défaut : 2)")
    analyseur.add_argument("--ecran", action="store_true",
                           help="ajoute une vraie capture d'écran de la fenêtre active (X11)")
    options = analyseur.parse_args()

    commande = options.commande[1:] if options.commande[:1] == ["--"] else options.commande
    session_libre = not commande
    if session_libre:
        commande = [os.environ.get("SHELL", "/bin/bash")]

    dossier: Path = options.dossier / options.groupe if options.groupe else options.dossier
    dossier.mkdir(parents=True, exist_ok=True)
    numero = prochain_numero(dossier)
    base = f"{numero:03d}_{slug(options.titre)}"
    (dossier / f"{base}.txt").touch()   # réserve le numéro : une capture lancée pendant celle-ci prendra le suivant

    hauteur_terminal = 40
    if sys.stdout.isatty():
        try:
            hauteur_terminal = max(10, os.get_terminal_size().lines)
        except OSError:
            pass
    ecran = pyte.HistoryScreen(options.colonnes, hauteur_terminal, history=50000)
    flux = pyte.ByteStream(ecran)

    def sur_octets(donnees: bytes) -> None:
        ecrire_tout(sys.stdout.fileno(), donnees)
        flux.feed(donnees)

    texte_commande = "" if session_libre else shlex.join(commande)
    if texte_commande:
        sur_octets(f"{sequences_de_l_invite()}{texte_commande}\r\n".encode())

    a_taper = None
    if options.saisie:
        a_taper = [l for l in options.saisie.read_text(encoding="utf-8").splitlines()
                   if l.strip() and not l.lstrip().startswith("#!")]
    invite = re.compile(options.invite) if options.invite else INVITE
    debut = time.monotonic()
    quand = dt.datetime.now()
    code = executer(commande, options.colonnes, hauteur_terminal, sur_octets, a_taper, invite)
    duree = time.monotonic() - debut

    # l'invite suivante, comme dans la fenêtre une fois la commande terminée
    if ecran.cursor.x:
        flux.feed(b"\r\n")
    flux.feed(sequences_de_l_invite().encode())
    lignes = lignes_de_l_ecran(ecran)
    curseur = (len(lignes) - 1, len(ANSI.sub(b"", sequences_de_l_invite().encode()).decode()))
    if options.depuis:                          # comme une capture d'une partie de la fenêtre
        debut_cadre = next((i for i, l in enumerate(lignes)
                            if options.depuis in "".join(l[x].data for x in range(options.colonnes))), 0)
        lignes = lignes[debut_cadre:]
    (dossier / f"{base}.txt").write_text(texte_brut(lignes, options.colonnes), encoding="utf-8")

    theme = THEMES["clair" if options.clair else "ubuntu"]
    duree_texte = f"{duree:.2f} s".replace(".", ",")
    infos = f"{quand:%d/%m/%Y %H:%M:%S} · {duree_texte} · code {code}"
    pages = [lignes[i:i + options.lignes] for i in range(0, len(lignes), options.lignes)] or [[]]
    fichiers = []
    for i, page in enumerate(pages, start=1):
        suffixe = f"_p{i}" if len(pages) > 1 else ""
        titre = options.titre + (f" ({i}/{len(pages)})" if len(pages) > 1 else "")
        nom = f"{base}{suffixe}.png"
        derniere = i == len(pages)
        position = (len(page) - 1, curseur[1]) if derniere else None
        dessiner(page, options.colonnes, titre, infos, theme, options.echelle, position).save(dossier / nom, optimize=True)
        fichiers.append(nom)

    if options.ecran:
        nom = f"{base}_ecran.png"
        erreur = capture_fenetre_active(dossier / nom)
        if erreur:
            print(f"capture : pas de capture d'écran ({erreur})", file=sys.stderr)
        else:
            fichiers.append(nom)

    commande_index = (texte_commande or "(session libre)").replace("|", "\\|")
    ajouter_a_l_index(dossier, f"| {numero:03d} | {quand:%d/%m/%Y %H:%M:%S} | {options.titre.replace('|', '/')} "
                               f"| `{commande_index}` | {duree_texte} | {code} | {', '.join(fichiers)} |")

    try:
        affiche = dossier.relative_to(Path.cwd())
    except ValueError:
        affiche = dossier
    print(f"capture : {affiche}/{fichiers[0]}"
          + (f" (+ {len(fichiers) - 1} autre(s))" if len(fichiers) > 1 else ""), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
