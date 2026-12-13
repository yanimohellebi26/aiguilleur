"""Le panneau du parcours d'un appel, dessiné comme le tableau de contrôle d'un poste d'aiguillage.

Les dix étapes de la passerelle sont des stations sur une voie. La voie empruntée par l'appel est
allumée ; une réponse prise dans le cache bifurque après la station 5 et rejoint la voie au journal.
Un refus allume un signal rouge à la station qui refuse, un arrêt simulé un signal orange.

Le dessin part de la trace que renvoie la passerelle (liste d'opérations : base, opération, résultat,
durée). Il sert à l'écran Console de l'interface et au site de relecture : la fonction renvoie un SVG
autonome, et chaque élément porte `data-ordre` pour que le site puisse l'allumer pas à pas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html import escape

ETAPES = [(1, "clé", "Redis"), (2, "quota", "Redis"), (3, "session", "Redis"), (4, "modèle", "Redis"),
          (5, "cache", "Redis"), (6, "budget", "Redis"), (7, "intention", "Cassandra"),
          (8, "fournisseur", "Fournisseur"), (9, "journal", "Cassandra"), (10, "solde", "Redis")]

# Couleurs des bases sur le fond du panneau (contrôlées pour ce fond : écart de teinte et contraste).
COULEURS_PANNEAU = {"Redis": "#f47230", "Cassandra": "#4f9cf2", "Fournisseur": "#13ad8a"}
FOND, VOIE_ETEINTE, VOIE_ALLUMEE = "#26332c", "#4b5b52", "#f2b705"
TEXTE, TEXTE_2, ROUGE, ORANGE = "#e3eae5", "#a3b3a9", "#ff7b6e", "#ffb347"

ETAPE_DU_REFUS = {"cle_inconnue": 1, "cle_revoquee": 1, "quota_depasse": 2, "session_close": 3,
                  "modele_non_autorise": 4, "modele_inconnu": 4, "aucun_modele": 4, "budget_epuise": 6,
                  "equipe_inconnue": 6}
ETAPE_DE_L_ARRET = {"apres_reservation": 6, "apres_intention": 7, "apres_fournisseur": 8,
                    "pendant_journal": 9, "apres_journal": 9}
MOTIFS = {"cle_inconnue": "clé inconnue", "cle_revoquee": "clé révoquée", "quota_depasse": "quota dépassé",
          "session_close": "session close", "modele_non_autorise": "modèle non autorisé",
          "modele_inconnu": "modèle inconnu", "aucun_modele": "aucun modèle", "budget_epuise": "budget épuisé",
          "equipe_inconnue": "équipe inconnue"}


def etape_de(base: str, operation: str) -> int | None:
    """La station d'une opération de la trace (None : le comptage d'un refus, hors parcours)."""
    o = operation
    if o.startswith("HINCRBY …:stats:heure"):
        return None
    if base == "Fournisseur" or ":fournisseur:" in o:
        return 8
    if "'en_cours'" in o:
        return 7
    if base == "Cassandra" and o.startswith("INSERT INTO"):
        return 9
    if o.startswith("MULTI"):
        return 10
    if "WATCH" in o or "budget_mensuel" in o:
        return 6
    if ":cache:" in o:
        return 5
    if any(m in o for m in ("fiches de repli", "ZINTERSTORE", "FROM modeles", ":modele:", "SISMEMBER")):
        return 4
    if ":session:" in o or "etapes 1" in o:
        return 3
    if ":quota:" in o:
        return 2
    if ":cle:" in o or "cles_api" in o:
        return 1
    return None


@dataclass
class Station:
    numero: int
    nom: str
    base: str
    etat: str = "sautee"            # sautee, visitee, refus, arret, echec
    ms: float = 0.0
    operations: int = 0
    bases: set = field(default_factory=set)
    note: str = ""


@dataclass
class Parcours:
    stations: list[Station]
    fin: int                        # dernière station atteinte sur la voie principale
    par_le_cache: bool = False
    reprise: int | None = None      # station où la voie reprend après la bifurcation (journal)


def parcours(trace: list[dict], verdict: str, motif: str | None = None, arret: str | None = None,
             essais: list[str] | None = None, latence_ms: int | None = None) -> Parcours:
    """Le parcours d'un appel d'après sa trace. `trace` : dicts avec base, operation, duree_ms."""
    stations = {n: Station(n, nom, base) for n, nom, base in ETAPES}
    for op in trace:
        n = etape_de(op["base"], op["operation"])
        if n is None:
            continue
        s = stations[n]
        s.etat, s.ms, s.operations = "visitee", s.ms + float(op["duree_ms"]), s.operations + 1
        s.bases.add(op["base"])
    atteintes = [n for n, s in stations.items() if s.etat == "visitee"]
    fin = max(atteintes, default=1)
    p = Parcours([stations[n] for n in sorted(stations)], fin)
    if verdict == "cache":
        p.par_le_cache, p.fin, p.reprise = True, 5, 9
        stations[5].note = "réponse trouvée"
    elif verdict == "refuse" and motif in ETAPE_DU_REFUS:
        n = ETAPE_DU_REFUS[motif]
        stations[n].etat, stations[n].note, p.fin = "refus", MOTIFS[motif], n
        for k in range(n + 1, 11):
            stations[k].etat = "sautee"
    if arret in ETAPE_DE_L_ARRET:
        n = ETAPE_DE_L_ARRET[arret]
        stations[n].etat, stations[n].note, p.fin = "arret", "arrêt simulé", n
        for k in range(n + 1, 11):
            stations[k].etat = "sautee"
    if verdict == "erreur":
        stations[8].etat, stations[8].note = "echec", "aucun fournisseur n'a répondu"
    f = stations[8]
    if f.etat in ("visitee", "echec"):
        tentatives = len(essais or [])
        details = []
        if latence_ms:
            details.append(f"+{_milliers(latence_ms)} ms" if tentatives > 1 else f"+{_milliers(latence_ms)} ms chez le fournisseur")
        if tentatives > 1:
            details.append(f"{tentatives} essais")
        f.note = f.note or ", ".join(details)
    return p


def _milliers(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _ms(v: float) -> str:
    return (f"{v:.1f}" if v >= 10 else f"{v:.2f}").replace(".", ",") + " ms"


def svg(p: Parcours, titre: str = "", largeur: int = 1000) -> str:
    """Le panneau en SVG autonome (police héritée de la page)."""
    x0, pas, y, y_bas = 58, 98, 86, 156
    xs = {s.numero: x0 + (s.numero - 1) * pas for s in p.stations}
    h = 214
    parties: list[str] = [
        f'<svg class="panneau" viewBox="0 0 {largeur} {h}" width="100%" role="img" '
        f'aria-label="{escape(titre or "Parcours de l’appel dans la passerelle")}" '
        'xmlns="http://www.w3.org/2000/svg" style="font-family: Overpass, \'Overpass Variable\', system-ui, sans-serif">',
        f'<rect x="0" y="0" width="{largeur}" height="{h}" rx="6" fill="{FOND}"/>',
    ]
    if titre:
        parties.append(f'<text x="24" y="30" fill="{TEXTE}" font-size="15" font-weight="600">{escape(titre)}</text>')
    # voies : d'abord éteintes, puis la partie allumée par-dessus
    principale = f"M {xs[1] - 30} {y} L {xs[10] + 30} {y}"
    bifurcation = (f"M {xs[5]} {y} C {xs[5] + 40} {y}, {xs[5] + 46} {y_bas}, {xs[5] + 92} {y_bas} "
                   f"L {xs[9] - 92} {y_bas} C {xs[9] - 46} {y_bas}, {xs[9] - 40} {y}, {xs[9]} {y}")
    parties.append(f'<path d="{principale}" stroke="{VOIE_ETEINTE}" stroke-width="3" fill="none"/>')
    parties.append(f'<path d="{bifurcation}" stroke="{VOIE_ETEINTE}" stroke-width="3" fill="none" stroke-dasharray="1 0"/>')
    parties.append(f'<text x="{(xs[5] + xs[9]) / 2}" y="{y_bas + 22}" fill="{TEXTE_2}" font-size="12" '
                   f'text-anchor="middle">bifurcation du cache : ni budget, ni intention, ni fournisseur</text>')
    ordre = 0
    segments = []
    for n in range(1, p.fin):
        segments.append((f"M {xs[n]} {y} L {xs[n + 1]} {y}", n))
    if p.par_le_cache:
        segments.append((bifurcation, 5.5))
        segments.append((f"M {xs[9]} {y} L {xs[10]} {y}", 9.5))
    for chemin, rang in segments:
        ordre = int(rang * 2)
        parties.append(f'<path class="voie" data-ordre="{ordre}" d="{chemin}" stroke="{VOIE_ALLUMEE}" '
                       'stroke-width="5" stroke-linecap="round" fill="none"/>')
    for s in p.stations:
        x, couleur = xs[s.numero], COULEURS_PANNEAU[s.base]
        ordre = (s.numero * 2 - 1) if not (p.par_le_cache and s.numero >= 9) else (s.numero * 2)
        rempli = s.etat in ("visitee", "refus", "arret", "echec")
        signal = {"refus": ROUGE, "echec": ROUGE, "arret": ORANGE}.get(s.etat)
        groupe = [f'<g class="station {s.etat}" data-ordre="{ordre}">']
        if signal:
            groupe.append(f'<circle cx="{x}" cy="{y}" r="17" fill="none" stroke="{signal}" stroke-width="3"/>')
        groupe.append(f'<circle cx="{x}" cy="{y}" r="10" fill="{couleur if rempli else FOND}" stroke="{couleur}" stroke-width="3"/>')
        if rempli and s.operations:
            groupe.append(f'<text x="{x}" y="{y - 28}" fill="{TEXTE_2}" font-size="12" text-anchor="middle">{_ms(s.ms)}</text>')
        # liseré de la couleur du fond : la voie du cache passe derrière les textes sans les barrer
        halo = f'stroke="{FOND}" stroke-width="5" stroke-linejoin="round" paint-order="stroke"'
        groupe.append(f'<text x="{x}" y="{y + 34}" fill="{TEXTE if rempli else TEXTE_2}" font-size="14" {halo} '
                      f'font-weight="{600 if rempli else 400}" text-anchor="middle">{s.numero}. {escape(s.nom)}</text>')
        if s.note:
            teinte = signal or TEXTE_2
            groupe.append(f'<text x="{x}" y="{y + 52}" fill="{teinte}" font-size="12" {halo} text-anchor="middle">{escape(s.note)}</text>')
        groupe.append("</g>")
        parties.extend(groupe)
    # légende des bases, en bas à gauche
    lx = 24
    for nom, couleur in COULEURS_PANNEAU.items():
        parties.append(f'<circle cx="{lx + 6}" cy="{h - 20}" r="6" fill="{couleur}"/>')
        parties.append(f'<text x="{lx + 18}" y="{h - 16}" fill="{TEXTE_2}" font-size="12">{nom}</text>')
        lx += 30 + 8 * len(nom)
    parties.append(f'<line x1="{largeur - 196}" y1="{h - 20}" x2="{largeur - 166}" y2="{h - 20}" stroke="{VOIE_ALLUMEE}" stroke-width="5" stroke-linecap="round"/>')
    parties.append(f'<text x="{largeur - 158}" y="{h - 16}" fill="{TEXTE_2}" font-size="12">voie suivie par l’appel</text>')
    parties.append("</svg>")
    return "\n".join(parties)


def depuis_reponse(rep, arret: str | None = None) -> Parcours:
    """Raccourci : le parcours d'une `Reponse` de la passerelle."""
    trace = [{"base": o.base, "operation": o.operation, "duree_ms": o.duree_ms} for o in rep.trace]
    return parcours(trace, rep.verdict, rep.motif, arret, list(rep.essais or []), rep.latence_ms)


def _boite(x: int, y: int, l: int, h: int, couleur: str, titre: str, lignes: list[str]) -> str:
    parties = [f'<rect x="{x}" y="{y}" width="{l}" height="{h}" rx="5" fill="#2d3b33" stroke="{couleur}" stroke-width="2"/>',
               f'<text x="{x + 16}" y="{y + 26}" fill="{TEXTE}" font-size="15" font-weight="650">{escape(titre)}</text>']
    for i, ligne in enumerate(lignes):
        parties.append(f'<text x="{x + 16}" y="{y + 48 + 18 * i}" fill="{TEXTE_2}" font-size="12.5">{escape(ligne)}</text>')
    return "\n".join(parties)


def schema_svg(largeur: int = 1000) -> str:
    """L'architecture : applications, passerelle, et ce que chaque base porte."""
    h = 330
    p = [f'<svg class="panneau" viewBox="0 0 {largeur} {h}" width="100%" role="img" '
         'aria-label="Architecture d’Aiguilleur : applications, passerelle, Redis, Cassandra, fournisseurs" '
         'xmlns="http://www.w3.org/2000/svg" style="font-family: Overpass, \'Overpass Variable\', system-ui, sans-serif">',
         f'<rect x="0" y="0" width="{largeur}" height="{h}" rx="6" fill="{FOND}"/>']
    # liaisons d'abord, sous les boîtes
    p.append(f'<path d="M 214 165 L 330 165" stroke="{VOIE_ALLUMEE}" stroke-width="5" stroke-linecap="round"/>')
    for y_cible, couleur in ((72, COULEURS_PANNEAU["Redis"]), (165, COULEURS_PANNEAU["Cassandra"]),
                             (258, COULEURS_PANNEAU["Fournisseur"])):
        p.append(f'<path d="M 590 165 C 630 165, 630 {y_cible}, 670 {y_cible}" stroke="{couleur}" stroke-width="3" fill="none"/>')
    p.append(_boite(24, 105, 190, 120, VOIE_ETEINTE, "Applications",
                    ["assistants, lots, agents", "une clé d’API chacune", "un quota, une équipe"]))
    p.append(_boite(330, 60, 260, 210, VOIE_ALLUMEE, "Passerelle",
                    ["API au format OpenAI : /v1", "ligne de commande, interface", "",
                     "1 clé  2 quota  3 session", "4 modèle  5 cache  6 budget", "7 intention  8 fournisseur",
                     "9 journal  10 solde"]))
    p.append(_boite(670, 22, 306, 100, COULEURS_PANNEAU["Redis"], "Redis : lu à chaque appel",
                    ["profils, quotas, budgets en cours, cache,", "index du catalogue, sessions, classements,",
                     "spans en cours"]))
    p.append(_boite(670, 132, 306, 84, COULEURS_PANNEAU["Cassandra"], "Cassandra : la référence et le journal",
                    ["comptes, clés, catalogue ; appels, sessions,", "consommation par équipe, traces d’agents"]))
    p.append(_boite(670, 226, 306, 84, COULEURS_PANNEAU["Fournisseur"], "Fournisseurs de modèles",
                    ["simulés par défaut ; OpenAI, Anthropic,", "Mistral et d’autres par connecteur"]))
    p.append("</svg>")
    return "\n".join(p)
