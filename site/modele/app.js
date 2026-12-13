/* Aiguilleur, site de relecture. Rejoue les données de window.AIGUILLEUR (enregistrées lors d'une exécution
   locale, voir src/aiguilleur/vitrine/enregistrement.py). Aucune dépendance, aucun appel réseau. */
"use strict";
(() => {
const D = window.AIGUILLEUR;
const NS = "http://www.w3.org/2000/svg";
const SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"];
const STATUTS = { ok: "#1e8e5a", cache: "#257de0", refus: "#c77700", erreur: "#c8352e", interrompu: "#8a6fb0" };
const BASES = { Redis: "#f47230", Cassandra: "#257de0", Fournisseur: "#00b894" };
const GRIS = "#b9c3bd", ENCRE = "#1c2621", ENCRE_2 = "#5b6660";
const MOTIFS = { cle_inconnue: "clé inconnue", cle_revoquee: "clé révoquée", modele_non_autorise: "modèle non autorisé",
  quota_depasse: "quota dépassé", budget_epuise: "budget épuisé", session_close: "session close",
  aucun_modele: "aucun modèle ne convient", modele_inconnu: "modèle inconnu", equipe_inconnue: "équipe inconnue" };
const reduit = matchMedia("(prefers-reduced-motion: reduce)").matches;

// --- petits outils -----------------------------------------------------------------------------------
function h(tag, attrs, ...enfants) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "html") e.innerHTML = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of enfants.flat(Infinity)) if (c != null && c !== false) e.append(c.nodeType ? c : String(c));
  return e;
}
function s(tag, attrs, ...enfants) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) e.setAttribute(k, v);
  for (const c of enfants.flat(Infinity)) if (c != null) e.append(c.nodeType ? c : String(c));
  return e;
}
const fr = (x, d = 0) => Number(x).toLocaleString("fr-FR", { minimumFractionDigits: d, maximumFractionDigits: d });
const euros = (x, d = 6) => x == null ? "—" : `${fr(x, d)} €`;
const microsEnEuros = (m, d = 6) => m == null ? "—" : euros(m / 1e6, d);
const motif = (m) => MOTIFS[m] || (m || "—").replaceAll("_", " ");
const de = (nom) => (/^[aeiouyéè]/i.test(nom) ? `d'${nom}` : `de ${nom}`);
const dateFr = (iso) => { const [a, m, j] = iso.slice(0, 10).split("-"); return `${j}/${m}/${a}`; };

function pas(max, n = 5) {
  const brut = max / n, p = 10 ** Math.floor(Math.log10(brut || 1));
  return [1, 2, 2.5, 5, 10].map((k) => k * p).find((k) => k >= brut) || p * 10;
}
function graduations(max, n = 5) {
  const k = pas(max, n), t = [];
  for (let v = 0; v <= max + 1e-9; v += k) t.push(+v.toFixed(10));
  if (t[t.length - 1] < max) t.push(+(t[t.length - 1] + k).toFixed(10));
  return t;
}
const decimalesDe = (k) => (k >= 1 ? 0 : Math.min(6, Math.ceil(-Math.log10(k))));

// --- bulle d'information au survol ---------------------------------------------------------------------
const bulle = h("div", { class: "bulle", role: "status" });
document.body.append(bulle);
document.addEventListener("pointermove", (ev) => {
  const cible = ev.target.closest && ev.target.closest("[data-bulle]");
  if (!cible) { bulle.classList.remove("visible"); return; }
  bulle.textContent = cible.getAttribute("data-bulle");
  bulle.classList.add("visible");
  const l = bulle.offsetWidth, ht = bulle.offsetHeight;
  bulle.style.left = `${Math.min(ev.clientX + 14, innerWidth - l - 8)}px`;
  bulle.style.top = `${ev.clientY + ht + 20 > innerHeight ? ev.clientY - ht - 12 : ev.clientY + 16}px`;
});

// --- composants -----------------------------------------------------------------------------------------
function chiffres(liste, grands) {
  return h("div", { class: "chiffres" + (grands ? " grands" : "") },
    liste.map(([etiquette, valeur, aide]) => h("div", { class: "chiffre" }, h("span", {}, etiquette), h("strong", {}, valeur),
      aide ? h("small", {}, aide) : null)));
}
function tableau(colonnes, lignes, options = {}) {
  const n = new Set(options.numeriques || []);
  return h("div", { class: "tableau" }, h("table", {},
    h("thead", {}, h("tr", {}, colonnes.map((c, i) => h("th", { class: n.has(i) ? "n" : null }, c)))),
    h("tbody", {}, lignes.map((l, j) => h("tr", { class: options.classe ? options.classe(l, j) : null },
      l.map((v, i) => {
        const classes = [n.has(i) ? "n" : "", i === options.base ? "base" : "", (options.code || []).includes(i) ? "code" : "",
          i === options.arbre ? "arbre" : ""].filter(Boolean).join(" ");
        const style = i === options.base && BASES[v] ? `border-left-color:${BASES[v]}` : null;
        return h("td", { class: classes || null, style }, v ?? "");
      }))))));
}
function segments(etiquette, options, actuelle, choisir) {
  const boite = h("div", {});
  if (etiquette) boite.append(h("span", { class: "etiquette" }, etiquette));
  const groupe = h("div", { class: "segments", role: "group", "aria-label": etiquette || null });
  for (const [valeur, texte] of options) {
    groupe.append(h("button", { type: "button", "aria-pressed": String(valeur === actuelle), onclick: () => {
      groupe.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", "false"));
      groupe.querySelector(`[data-v="${CSS.escape(String(valeur))}"]`).setAttribute("aria-pressed", "true");
      choisir(valeur);
    }, "data-v": valeur }, texte));
  }
  boite.append(groupe);
  return boite;
}
function legende(elements) {
  return h("div", { class: "legende" }, elements.map(([nom, couleur]) => h("span", {}, h("i", { style: `background:${couleur}` }), nom)));
}
function panneau(svgTexte, animer = true) {
  const cadre = h("div", { class: "panneau-cadre", html: svgTexte });
  if (animer && !reduit) {
    cadre.classList.add("anime");
    cadre.querySelectorAll(".voie").forEach((v) => {
      v.setAttribute("pathLength", "1");
      v.style.animationDelay = `${0.15 + 0.16 * Number(v.dataset.ordre || 0)}s`;
    });
    cadre.querySelectorAll(".station").forEach((g) => { g.style.animationDelay = `${0.1 + 0.16 * Number(g.dataset.ordre || 0)}s`; });
  }
  return cadre;
}

// Un graphe se dessine à la largeur de son conteneur, et se redessine quand la fenêtre change.
const graphes = new Set();
function graphe(titre, sous, dessiner, elementsDeLegende) {
  const zone = h("div", {});
  const boite = h("figure", { class: "graphe", style: "margin-left:0;margin-right:0" },
    titre ? h("h4", {}, titre) : null, sous ? h("p", { class: "sous" }, sous) : null,
    elementsDeLegende ? legende(elementsDeLegende) : null, zone);
  const tracer = () => { if (!boite.isConnected || !zone.clientWidth) return; zone.replaceChildren(dessiner(zone.clientWidth)); };
  boite._tracer = tracer;
  graphes.add(boite);
  requestAnimationFrame(tracer);
  return boite;
}
let minuterie;
addEventListener("resize", () => { clearTimeout(minuterie); minuterie = setTimeout(() => graphes.forEach((g) => g.isConnected ? g._tracer() : graphes.delete(g)), 120); });

function axeY(svg, y, ticks, largeur, gauche, format) {
  const g = s("g", { class: "grille" }), a = s("g", { class: "axe" });
  for (const t of ticks) {
    g.append(s("line", { x1: gauche, x2: largeur, y1: y(t), y2: y(t) }));
    a.append(s("text", { x: gauche - 8, y: y(t) + 4, "text-anchor": "end" }, format(t)));
  }
  svg.append(g, a);
}

// Lignes sur un axe x par catégories (essais de charge).
function courbes(categories, series, { hauteur = 240, format = (v) => fr(v), formatBulle = format, nomX = "" } = {}) {
  return (L) => {
    const gauche = 52, droite = 14, haut = 10, bas = 30, H = hauteur;
    const max = Math.max(...series.flatMap((x) => x.valeurs)) * 1.06, ticks = graduations(max, 4);
    const x = (i) => gauche + (L - gauche - droite) * (categories.length === 1 ? 0.5 : i / (categories.length - 1));
    const y = (v) => haut + (H - haut - bas) * (1 - v / ticks[ticks.length - 1]);
    const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
    axeY(svg, y, ticks, L - droite, gauche, (t) => fr(t, decimalesDe(pas(max, 4))));
    const ax = s("g", { class: "axe" });
    categories.forEach((c, i) => ax.append(s("text", { x: x(i), y: H - 8, "text-anchor": "middle" }, c)));
    svg.append(ax);
    for (const serie of series) {
      svg.append(s("path", { d: serie.valeurs.map((v, i) => `${i ? "L" : "M"}${x(i)},${y(v)}`).join(""), fill: "none",
        stroke: serie.couleur, "stroke-width": 2, "stroke-linejoin": "round" }));
      serie.valeurs.forEach((v, i) => {
        const texte = `${serie.nom}\n${nomX}${categories[i]} : ${formatBulle(v)}`;
        svg.append(s("circle", { cx: x(i), cy: y(v), r: 4.5, fill: serie.couleur, stroke: "#fff", "stroke-width": 1.5 }),
          s("circle", { cx: x(i), cy: y(v), r: 12, fill: "transparent", "data-bulle": texte }));
      });
    }
    return svg;
  };
}

// Barres, verticales (catégories en x) ou horizontales (catégories en y), éventuellement empilées.
function barres(categories, piles, { horizontal = false, hauteur = 240, format = (v) => fr(v), bulle } = {}) {
  return (L) => {
    const totaux = categories.map((_, i) => piles.reduce((a, p) => a + (p.valeurs[i] || 0), 0));
    const max = Math.max(...totaux, 1e-9) * 1.04, ticks = graduations(max, horizontal ? 4 : 4);
    const dec = decimalesDe(pas(max, 4));
    if (horizontal) {
      const gauche = Math.min(200, 12 + 7.2 * Math.max(...categories.map((c) => String(c).length))), droite = 16;
      const ligne = 26, haut = 4, H = categories.length * ligne + 30;
      const x = (v) => gauche + (L - gauche - droite) * v / ticks[ticks.length - 1];
      const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
      const g = s("g", { class: "grille" }), a = s("g", { class: "axe" });
      for (const t of ticks) {
        g.append(s("line", { x1: x(t), x2: x(t), y1: haut, y2: H - 24 }));
        a.append(s("text", { x: x(t), y: H - 6, "text-anchor": "middle" }, fr(t, dec)));
      }
      svg.append(g, a);
      categories.forEach((c, i) => {
        const yc = haut + i * ligne + ligne / 2;
        svg.append(s("text", { x: gauche - 8, y: yc + 4, "text-anchor": "end", fill: ENCRE, "font-size": 12.5 }, c));
        let base = 0;
        piles.forEach((p) => {
          const v = p.valeurs[i] || 0; if (!v) return;
          svg.append(s("rect", { x: x(base), y: yc - 7, width: Math.max(1, x(base + v) - x(base) - (base ? 0 : 0)), height: 14, rx: 3,
            fill: p.couleur, "data-bulle": bulle ? bulle(i, p) : `${c}\n${format(v)}` }));
          base += v;
        });
      });
      return svg;
    }
    const gauche = 52, droite = 8, haut = 8, bas = 28, H = hauteur;
    const y = (v) => haut + (H - haut - bas) * (1 - v / ticks[ticks.length - 1]);
    const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
    axeY(svg, y, ticks, L - droite, gauche, (t) => fr(t, dec));
    const pasX = (L - gauche - droite) / categories.length, l = Math.max(2, Math.min(34, pasX - 3));
    const a = s("g", { class: "axe" }), saut = Math.ceil(categories.length / Math.max(1, Math.floor((L - gauche) / 44)));
    categories.forEach((c, i) => {
      const xc = gauche + pasX * i + pasX / 2;
      if (i % saut === 0) a.append(s("text", { x: xc, y: H - 8, "text-anchor": "middle" }, c));
      let base = 0;
      piles.forEach((p, k) => {
        const v = p.valeurs[i] || 0; if (!v) return;
        const dessus = piles.slice(k + 1).every((q) => !(q.valeurs[i] || 0));
        svg.append(s("rect", { x: xc - l / 2, y: y(base + v), width: l, height: Math.max(0.5, y(base) - y(base + v) - (base ? 2 : 0)),
          rx: dessus ? 3 : 0, fill: p.couleur, "data-bulle": bulle ? bulle(i, p) : `${c}\n${p.nom ? p.nom + " : " : ""}${format(v)}` }));
        base += v;
      });
    });
    svg.append(a);
    return svg;
  };
}

// --- routage --------------------------------------------------------------------------------------------
const ECRANS = {};
const ecran = (id) => document.getElementById(id);
function aller() {
  const id = (location.hash || "#accueil").slice(1);
  const cible = ECRANS[id] ? id : "accueil";
  document.querySelectorAll("section.ecran").forEach((x) => x.classList.toggle("actif", x.id === cible));
  document.querySelectorAll("nav a").forEach((a) => a.toggleAttribute("aria-current", a.getAttribute("href") === `#${cible}`));
  document.querySelectorAll("nav a[aria-current]").forEach((a) => a.setAttribute("aria-current", "page"));
  const section = ecran(cible);
  if (!section.dataset.fait) { ECRANS[cible](section.querySelector(".contenu")); section.dataset.fait = "1"; }
  else section.querySelectorAll(".graphe").forEach((g) => g._tracer && g._tracer());
  if (section._entrer) section._entrer();
  document.title = `${section.querySelector("h1").textContent} : Aiguilleur`;
}
addEventListener("hashchange", () => { aller(); scrollTo(0, 0); });

// --- vue d'ensemble -------------------------------------------------------------------------------------
function phraseDeLAppel(c) {
  if (c.message) return `Arrêt simulé « ${c.arret} » : la passerelle s'est arrêtée entre deux écritures ; la réconciliation a ensuite consigné l'appel.`;
  if (c.verdict === "refuse") return `Refusé à l'étape du ${c.motif === "modele_non_autorise" ? "modèle" : "contrôle"} : ${motif(c.motif)}. Aucun fournisseur sollicité, rien au journal.`;
  if (c.verdict === "cache") return `Réponse reprise du cache Redis en ${fr(c.passerelle_ms, 1)} ms : ni budget, ni intention, ni fournisseur ; l'appel est tout de même journalisé.`;
  if (c.essais.length > 1) return `${c.essais.length} essais : ${c.essais[0].split(":")[0]} est en panne, la passerelle passe au modèle de secours ${c.modele_servi}, chez ${c.fournisseur}.`;
  return `Servi par ${c.modele_servi} (${c.fournisseur}) : ${fr(c.passerelle_ms, 1)} ms dans la passerelle et les bases, ${fr(c.latence_ms)} ms chez le fournisseur simulé.`;
}

ECRANS.accueil = (racine) => {
  racine.append(panneau(D.schema, false));
  const m = D.charge && D.charge.mesures;
  if (m) {
    const un = m.find((x) => x.charge === "miss" && x.travailleurs === 1 && x.clients === 1);
    const meilleur = m.reduce((a, b) => (b.debit_par_s > a.debit_par_s ? b : a));
    const mixte = m.find((x) => x.charge === "mixte" && x.travailleurs === 1 && x.clients === 1);
    racine.append(chiffres([
      ["Durée ajoutée par la passerelle, 95e centile", `${fr(un.passerelle_p95_ms, 2)} ms`, "un client, aucune réponse réutilisable, hors attente du fournisseur"],
      ["Débit mesuré sur un portable", `${fr(meilleur.debit_par_s)} appels/s`, `${meilleur.travailleurs} processus, ${meilleur.clients} clients, réponses en cache`],
      ["Appels servis par le cache, trafic mixte", `${fr(100 * mixte.part_cache)} %`, "500 questions tirées selon une loi de Zipf"],
    ], true));
  }
  racine.append(h("h2", { class: "titre" }, "Un appel dans la passerelle"),
    h("p", { class: "note", style: "margin:0 0 14px" }, "Cinq appels réels de la console, rejoués sur le panneau : chaque station s'allume quand l'étape a été franchie, avec sa durée mesurée."));
  const zone = h("div", {}), phrase = h("p", { class: "note" });
  const montrer = (cle) => { const c = D.console.find((x) => x.cle === cle); zone.replaceChildren(panneau(c.panneau)); phrase.textContent = phraseDeLAppel(c); };
  racine.append(segments(null, D.console.map((c) => [c.cle, c.titre]), D.console[0].cle, montrer), zone, phrase);
  montrer(D.console[0].cle);
  const g = h("div", { class: "grille-2" });
  g.append(h("div", {}, h("h2", { class: "titre" }, "Redis, par famille de clés"),
    tableau(["famille de clés", "type", "clés"], D.bases.redis, { numeriques: [2], code: [0] })),
  h("div", {}, h("h2", { class: "titre" }, "Cassandra, une table par question"),
    tableau(["table", "clé de partition", "clustering"], D.bases.cassandra, { code: [0] })));
  racine.append(g);
};

// --- console --------------------------------------------------------------------------------------------
ECRANS.console = (racine) => {
  const zone = h("div", {});
  const montrer = (cle) => {
    const c = D.console.find((x) => x.cle === cle), d = c.demande;
    const verdict = c.message ? ["refus", `Arrêt simulé « ${c.arret} » : ${c.message}.`]
      : c.verdict === "refuse" ? ["refus", `Refusé : ${motif(c.motif)}. Aucun fournisseur sollicité, rien dans le journal.`]
      : c.verdict === "erreur" ? ["erreur", `Erreur : aucun fournisseur n'a répondu (${c.essais.join(", ")}).`]
      : ["ok", `${c.verdict === "cache" ? "Servi par le cache" : "Servi par un fournisseur"} : ${c.modele_servi} (${c.fournisseur})`
        + (c.essais.length > 1 ? `, après ${c.essais.length} essais : ${c.essais.map((e) => e.replace(":echec", " en échec")).join(", puis ")}.` : ".")];
    const g = h("div", { class: "grille-console" },
      h("div", {}, h("div", { class: "requete" }, h("span", { class: "etiquette" }, "Requête"), d.prompt),
        h("dl", { class: "fiche" }, [["Application", d.application], ["Modèle", d.modele], ["Tâche", d.tache],
          ["Température", fr(d.temperature, 1)], ["Sortie maximale", `${d.sortie_max} tokens`],
          ["Arrêt simulé", c.arret || "aucun"]].map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]))),
      h("div", {}, h("div", { class: `verdict ${verdict[0]}` }, verdict[1]),
        chiffres([["Tokens (entrée + sortie)", `${c.tokens[0]} + ${c.tokens[1]}`],
          ["Coût", c.cout_micros == null ? "—" : `${fr(c.cout_micros)} µ€`],
          ["Passerelle et bases", `${fr(c.passerelle_ms, 1)} ms`],
          ["Quota restant (minute)", c.quota_restant ?? "—"],
          ["Budget restant (mois)", c.budget_restant == null ? "—" : euros(c.budget_restant, 2)],
          ["Fournisseur (simulé)", c.latence_ms ? `${fr(c.latence_ms)} ms` : "—"]])));
    zone.replaceChildren(g, panneau(c.panneau),
      h("h2", { class: "titre" }, "Trace"),
      tableau(["n°", "base", "opération", "résultat", "ms"], c.trace.map((o, i) => [i + 1, o.base, o.operation, String(o.resultat ?? "").replaceAll(" → ", ", puis "), fr(o.ms, 2)]),
        { numeriques: [0, 4], base: 1, code: [2] }));
    if (c.bases) zone.append(h("h2", { class: "titre" }, "Ce que contient chaque base pour cet appel"),
      h("div", { class: "grille-2" }, h("div", {}, h("h3", {}, "Redis"), tableau(["clé", "contenu"], c.bases.redis, { code: [0] })),
        h("div", {}, h("h3", {}, "Cassandra"), tableau(["table", "contenu"], c.bases.cassandra))));
    if (c.texte) zone.append(h("details", {}, h("summary", {}, "Texte de la réponse (simulé)"), h("p", {}, c.texte)));
  };
  racine.append(segments("Appel enregistré", D.console.map((c) => [c.cle, c.titre]), D.console[0].cle, montrer), zone);
  montrer(D.console[0].cle);
};

// --- trafic en direct -----------------------------------------------------------------------------------
ECRANS.trafic = (racine) => {
  const T = D.trafic, R = T.releves, fin = R[R.length - 1].t, depart = R[0];
  const VERD = [["ok", "servis", STATUTS.ok], ["cache", "par le cache", STATUTS.cache], ["refus", "refusés", STATUTS.refus], ["erreurs", "erreurs", STATUTS.erreur]];
  const debits = R.slice(1).map((r, i) => {
    const avant = R[i], duree = Math.max(r.t - avant.t, 0.5);
    return { t0: avant.t, t1: r.t, ...Object.fromEntries(VERD.map(([k]) => [k, Math.max(0, r[k] - avant[k]) / duree])) };
  });
  const maxDebit = Math.max(...debits.map((d) => VERD.reduce((a, [k]) => a + d[k], 0)));
  let indice = 0, horloge = null;
  const barre = h("i", {}), temps = h("span", {});
  const bilan = T.bilan, v = bilan.verdicts;
  const resume = h("p", { class: "note" }, `Lot complet : ${bilan.appels} appels en ${fr(bilan.secondes, 1)} s, ${T.clients} clients simultanés. `
    + `Temps dans la passerelle : ${fr(bilan.passerelle_ms_mediane, 2)} ms en médiane, ${fr(bilan.passerelle_ms_p95, 2)} ms au 95e centile. `
    + `Verdicts : ${Object.entries(v).map(([k, n]) => `${n} ${{ servi: "servis", cache: "par le cache", refuse: "refusés", erreur: "en erreur" }[k] || k}`).join(", ")}.`);
  const compteurs = h("div", {}), courbe = h("div", {}), recents = h("div", {}), etat = h("div", {});

  const dessinerCourbe = (n) => (L) => {
    const gauche = 40, droite = 10, haut = 22, bas = 26, H = 190;
    const ticks = graduations(maxDebit * 1.05, 4);
    const x = (t) => gauche + (L - gauche - droite) * t / fin, y = (q) => haut + (H - haut - bas) * (1 - q / ticks[ticks.length - 1]);
    const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
    axeY(svg, y, ticks, L - droite, gauche, (t) => fr(t));
    const a = s("g", { class: "axe" });
    for (let t = 0; t <= fin; t += pas(fin, 6)) a.append(s("text", { x: x(t), y: H - 6, "text-anchor": "middle" }, `${fr(t)} s`));
    svg.append(a);
    const visibles = debits.slice(0, n);
    let bas_ = visibles.map(() => 0);
    for (const [k, nom, couleur] of VERD) {
      visibles.forEach((d, i) => {
        const q = d[k]; if (!q) return;
        svg.append(s("rect", { x: x(d.t0), width: Math.max(0.5, x(d.t1) - x(d.t0)), y: y(bas_[i] + q), height: y(bas_[i]) - y(bas_[i] + q),
          fill: couleur, opacity: 0.92, "data-bulle": `de ${fr(d.t0, 1)} à ${fr(d.t1, 1)} s\n${nom} : ${fr(q, 1)} par seconde` }));
        bas_[i] += q;
      });
    }
    if (T.panne.a != null) {
      const xp = x(T.panne.a), xf = x(Math.min(fin, T.panne.a + T.panne.duree));
      svg.append(s("rect", { x: xp, y: haut, width: xf - xp, height: H - haut - bas, fill: STATUTS.erreur, opacity: 0.06 }),
        s("line", { x1: xp, x2: xp, y1: haut - 6, y2: H - bas, stroke: ENCRE, "stroke-dasharray": "3 3" }),
        s("text", { x: xp + 6, y: haut - 8, fill: ENCRE, "font-size": 12 }, `panne ${de(T.panne.fournisseur)} déclarée (${T.panne.duree} s)`));
    }
    return svg;
  };

  const montrer = (i) => {
    const r = R[i];
    compteurs.replaceChildren(chiffres([["Appels du jour", fr(r.appels)], ["Servis", fr(r.ok)], ["Par le cache", fr(r.cache)],
      ["Refusés", fr(r.refus)], ["Erreurs", fr(r.erreurs)], ["Interrompus", fr(r.interrompus)]]),
      h("p", { class: "note" }, `Compteurs lus dans le HASH aiguilleur:stats:jour:${T.jour}. Tokens épargnés par le cache : ${fr(r.tokens_economises)} ; dépense évitée : ${microsEnEuros(r.micros_economises)}.`));
    courbe.replaceChildren(graphe("Appels par seconde, par verdict", "écart entre deux relevés des compteurs Redis, une fois par seconde", dessinerCourbe(i),
      VERD.map(([, nom, c]) => [nom, c])));
    recents.replaceChildren(h("h3", {}, "Derniers appels, LIST ", h("code", {}, "aiguilleur:recents:appels")),
      tableau(["heure (UTC)", "application", "modèle", "statut", "tokens", "coût €"],
        r.recents.map((x) => [x[0], x[1], x[2], x[3], fr(x[4]), fr(Number(x[5]), 6)]), { numeriques: [4, 5] }));
    const f = Object.entries(r.fournisseurs);
    etat.replaceChildren(h("h3", {}, "Fournisseurs : échecs récents et suspensions"),
      h("div", {}, f.map(([nom, e]) => h("span", { class: "pastille", style: `background:${e.suspendu ? STATUTS.erreur : e.panne ? STATUTS.refus : STATUTS.ok}` },
        e.suspendu ? `${nom} suspendu ${e.suspendu} s` : e.panne ? `${nom} en panne` : nom))),
      tableau(["fournisseur", "échecs", "suspendu", "panne simulée"], f.map(([nom, e]) => [nom, e.echecs, e.suspendu ? `${e.suspendu} s` : "non", e.panne ? `${e.panne} s` : "—"]),
        { numeriques: [1] }),
      h("p", { class: "note" }, `Sessions d'agents actives : ${r.sessions} (ZSET aiguilleur:sessions:actives). Après ${T.seuil_echecs} échecs, la passerelle suspend le fournisseur et passe au modèle de secours.`));
    barre.style.width = `${(100 * r.t) / fin}%`;
    temps.textContent = `${fr(r.t)} s sur ${fr(fin)} s`;
  };
  const jouer = () => {
    clearInterval(horloge); indice = 0; montrer(0);
    if (reduit) { indice = R.length - 1; montrer(indice); return; }
    horloge = setInterval(() => { indice += 1; montrer(indice); if (indice >= R.length - 1) clearInterval(horloge); }, 500);
  };
  racine.append(h("div", { class: "commandes" }, h("button", { class: "bouton", type: "button", onclick: jouer }, "Rejouer le trafic")),
    h("div", { class: "lecture" }, h("span", {}, `Relecture accélérée deux fois : ${T.appels} appels, ${T.clients} clients, panne ${de(T.panne.fournisseur)} après ${fr(T.panne.a)} s.`)),
    h("div", { class: "lecture" }, h("div", { class: "barre" }, barre), temps),
    compteurs, courbe, h("div", { class: "grille-2" }, recents, etat), resume);
  racine.closest("section")._entrer = jouer;
};

// --- historique -----------------------------------------------------------------------------------------
ECRANS.historique = (racine) => {
  const Hs = D.historique, apps = Object.keys(Hs.applications);
  const zoneApp = h("div", {}), zoneEquipe = h("div", {});
  const ORDRE = [["ok", "servis"], ["cache", "par le cache"], ["erreur", "erreurs"], ["interrompu", "interrompus"]];
  const montrerApp = (app) => {
    const a = Hs.applications[app];
    zoneApp.replaceChildren(
      h("pre", { class: "requete mono", style: "white-space:pre-wrap;margin:8px 0" }, "SELECT … FROM appels_par_application_jour WHERE app_id = ? AND jour = ?"),
      graphe(`Appels de ${app} par heure, le ${dateFr(Hs.jour)}`, `${fr(a.total)} appels dans la partition (${app}, ${Hs.jour})`,
        barres(a.par_heure.map((x) => `${x.heure} h`), ORDRE.map(([k, nom]) => ({ nom, couleur: STATUTS[k], valeurs: a.par_heure.map((x) => x[k] || 0) })),
          { hauteur: 200, bulle: (i, p) => `${a.par_heure[i].heure} h UTC\n${p.nom} : ${fr(p.valeurs[i])}` }),
        ORDRE.map(([k, nom]) => [nom, STATUTS[k]])),
      h("h3", {}, "Derniers appels du jour"),
      // la colonne « session » n'apparaît que si l'un des appels appartient à une session d'agent
      a.derniers.some((l) => l[7])
        ? tableau(["heure (UTC)", "modèle", "statut", "entrée", "sortie", "coût €", "durée ms", "session"],
            a.derniers.map((l) => [l[0], l[1], l[2], fr(l[3]), fr(l[4]), fr(l[5], 6), fr(l[6]), l[7] ? "oui" : ""]), { numeriques: [3, 4, 5, 6] })
        : tableau(["heure (UTC)", "modèle", "statut", "entrée", "sortie", "coût €", "durée ms"],
            a.derniers.map((l) => [l[0], l[1], l[2], fr(l[3]), fr(l[4]), fr(l[5], 6), fr(l[6])]), { numeriques: [3, 4, 5, 6] }),
      h("p", { class: "note" }, "Les lignes arrivent déjà triées du plus récent au plus ancien : appel_id DESC est la colonne de clustering."));
  };
  let equipe = Object.keys(Hs.equipes).sort()[0], regroupement = "jour";
  const montrerEquipe = () => {
    const e = Hs.equipes[equipe], groupes = new Map();
    for (const l of e.lignes) {
      const cle = { jour: dateFr(l[0]).slice(0, 5), application: l[1], modele: l[2] }[regroupement];
      const g = groupes.get(cle) || [0, 0, 0, 0, 0];
      g[0] += l[3]; g[1] += l[4]; g[2] += l[5]; g[3] += l[6]; g[4] += l[7];
      groupes.set(cle, g);
    }
    let lignes = [...groupes.entries()];
    lignes = regroupement === "jour" ? lignes.sort((a, b) => a[0].split("/").reverse().join() < b[0].split("/").reverse().join() ? -1 : 1) : lignes.sort((a, b) => b[1][4] - a[1][4]);
    const total = e.lignes.reduce((a, l) => a + l[7], 0);
    const nom = { jour: "jour", application: "application", modele: "modèle" }[regroupement];
    zoneEquipe.replaceChildren(
      chiffres([["Dépense du mois", euros(total, 2)], ["Budget mensuel", euros(e.budget, 2)], ["Lignes lues", fr(e.lignes.length), "toutes dans une partition (equipe_id, mois)"]]),
      graphe(`Coût par ${nom}, en euros`, `équipe ${equipe}, ${Hs.mois}`,
        barres(lignes.map((l) => l[0]), [{ nom: "coût", couleur: SERIES[0], valeurs: lignes.map((l) => l[1][4]) }],
          { horizontal: regroupement !== "jour", hauteur: 220, bulle: (i) => `${lignes[i][0]}\n${fr(lignes[i][1][0])} appels, dont ${fr(lignes[i][1][1])} par le cache\n${euros(lignes[i][1][4], 4)}` })),
      tableau([nom, "appels", "dont cache", "erreurs", "tokens", "coût €"], lignes.map(([k, g]) => [k, fr(g[0]), fr(g[1]), fr(g[2]), fr(g[3]), fr(g[4], 4)]),
        { numeriques: [1, 2, 3, 4, 5] }),
      h("p", { class: "note" }, "La somme par jour, application ou modèle se fait ici, sur des lignes déjà consolidées : Cassandra ne regroupe pas."));
  };
  const inc = Hs.incident;
  racine.append(h("h2", { class: "titre", style: "margin-top:0" }, "Les appels d'une application, un jour"),
    segments("Application", apps.map((a) => [a, a]), apps[0], montrerApp), zoneApp,
    h("h2", { class: "titre" }, "La consommation d'une équipe sur le mois"),
    h("div", { class: "commandes" }, segments("Équipe", Object.keys(Hs.equipes).sort().map((x) => [x, x]), equipe, (x) => { equipe = x; montrerEquipe(); }),
      segments("Regrouper par", [["jour", "jour"], ["application", "application"], ["modele", "modèle"]], regroupement, (x) => { regroupement = x; montrerEquipe(); })),
    h("pre", { class: "requete mono", style: "white-space:pre-wrap;margin:0 0 8px" }, "SELECT … FROM usage_par_equipe_mois WHERE equipe_id = ? AND mois = ?"),
    zoneEquipe);
  if (inc) racine.append(h("h2", { class: "titre" }, `Les erreurs d'un modèle : ${inc.modele}, le ${dateFr(inc.jour)}`),
    h("pre", { class: "requete mono", style: "white-space:pre-wrap;margin:0 0 8px" }, "SELECT … FROM appels_par_modele_jour WHERE modele_id = ? AND jour = ? AND statut = 'erreur'"),
    tableau(["heure (UTC)", "statut", "application", "tokens", "durée ms", "erreur"], inc.lignes.map((l) => [l[0], l[1], l[2], fr(l[3]), fr(l[4]), l[5]]), { numeriques: [3, 4] }),
    h("p", { class: "note" }, `${fr(inc.n)} erreurs dans la partition (${inc.modele}, ${inc.jour})${inc.jour === D.trafic.jour ? ", la plupart pendant la panne rejouée dans l'écran Trafic" : ""}. Le statut est la première colonne de clustering : les erreurs d'un modèle forment une tranche contiguë de la partition, lue sans filtrage.`));
  montrerApp(apps[0]); montrerEquipe();
};

// --- catalogue ------------------------------------------------------------------------------------------
ECRANS.catalogue = (racine) => {
  const C = D.catalogue, taches = [...new Set(C.modeles.flatMap((m) => m.taches))].sort();
  let choisies = new Set(["code"]);
  const zone = h("div", {});
  const nuage = (retenus) => (L) => {
    const gauche = 46, droite = 16, haut = 12, bas = 30, H = 300;
    const prix = C.modeles.map((m) => Math.max(m.prix_mixte, 0.01)), lmin = Math.log10(Math.min(...prix)) - 0.1, lmax = Math.log10(Math.max(...prix)) + 0.1;
    const q = C.modeles.map((m) => m.qualite), qmin = Math.floor(Math.min(...q) / 10) * 10 - 2, qmax = Math.ceil(Math.max(...q) / 10) * 10;
    const x = (p) => gauche + (L - gauche - droite) * (Math.log10(Math.max(p, 0.01)) - lmin) / (lmax - lmin);
    const y = (v) => haut + (H - haut - bas) * (1 - (v - qmin) / (qmax - qmin));
    const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
    const g = s("g", { class: "grille" }), a = s("g", { class: "axe" });
    for (let v = Math.ceil(qmin / 10) * 10; v <= qmax; v += 10) { g.append(s("line", { x1: gauche, x2: L - droite, y1: y(v), y2: y(v) })); a.append(s("text", { x: gauche - 8, y: y(v) + 4, "text-anchor": "end" }, v)); }
    for (const p of [0.01, 0.03, 0.1, 0.3, 1, 3, 10, 30]) if (Math.log10(p) >= lmin && Math.log10(p) <= lmax) {
      g.append(s("line", { x1: x(p), x2: x(p), y1: haut, y2: H - bas })); a.append(s("text", { x: x(p), y: H - 8, "text-anchor": "middle" }, fr(p, p < 1 ? 2 : 0)));
    }
    svg.append(g, a);
    const tri = [...C.modeles].sort((m1, m2) => retenus.has(m1.id) - retenus.has(m2.id));
    for (const m of tri) {
      const r = retenus.has(m.id);
      svg.append(s("circle", { cx: x(m.prix_mixte), cy: y(m.qualite), r: 5.5, fill: r ? SERIES[0] : GRIS, stroke: "#fff", "stroke-width": 1.5,
        "data-bulle": `${m.nom} (${m.id})\nprix mixte ${fr(m.prix_mixte, 2)} € par million de tokens\nqualité ${m.qualite}, contexte ${fr(m.contexte)} tokens` }));
      if (r && retenus.size <= 8) svg.append(s("text", { x: x(m.prix_mixte) + 9, y: y(m.qualite) + 4, "font-size": 11.5, fill: ENCRE }, m.id));
    }
    return svg;
  };
  const montrer = () => {
    const retenus = C.modeles.filter((m) => [...choisies].every((t) => m.taches.includes(t))).sort((a, b) => a.prix_mixte - b.prix_mixte);
    zone.replaceChildren(
      tableau(["modèle", "nom", "fournisseur", "tâches", "contexte", "qualité", "tarif entrée / sortie (€/M)", "prix mixte"],
        retenus.map((m) => [m.id, m.nom, m.fournisseur, m.taches.join(", "), fr(m.contexte), m.qualite, `${fr(m.prix_entree, 2)} / ${fr(m.prix_sortie, 2)}`, fr(m.prix_mixte, 4)]),
        { numeriques: [4, 5, 7] }),
      h("p", { class: "note" }, `${retenus.length} modèle(s) sur ${C.modeles.length}. Dans l'application, la recherche croise les ensembles Redis par tâche avec l'ensemble trié des prix (ZINTERSTORE), puis lit les fiches retenues.`),
      graphe(`Prix et qualité des ${C.modeles.length} modèles du catalogue`, "prix mixte en euros par million de tokens, échelle logarithmique ; qualité en ordonnée",
        nuage(new Set(retenus.map((m) => m.id))), [["retenu par la recherche", SERIES[0]], ["autre modèle du catalogue", GRIS]]));
  };
  const puces = h("div", { class: "segments", role: "group", "aria-label": "Tâches" }, taches.map((t) => h("button", { type: "button", "aria-pressed": String(choisies.has(t)),
    onclick: (ev) => { choisies.has(t) ? choisies.delete(t) : choisies.add(t); ev.currentTarget.setAttribute("aria-pressed", String(choisies.has(t))); montrer(); } }, t)));
  const P = C.palmares, appels = P[C.noms.appels];
  racine.append(h("h2", { class: "titre", style: "margin-top:0" }, "Recherche de modèles"), h("span", { class: "etiquette" }, "Tâches requises (toutes)"), puces, zone,
    h("h2", { class: "titre" }, "Classements sur sept jours"),
    h("p", { class: "note", style: "margin:0" }, `ZUNIONSTORE des classements quotidiens du ${dateFr(C.jours[0])} au ${dateFr(C.jours[1])}, puis ZRANGE … REV WITHSCORES.`),
    graphe("Modèles les plus appelés", null, barres(appels.map((x) => x[0]), [{ nom: "appels", couleur: SERIES[0], valeurs: appels.map((x) => x[1]) }],
      { horizontal: true, bulle: (i) => `${appels[i][0]}\n${fr(appels[i][1])} appels` })),
    h("div", { class: "grille-2" },
      h("div", {}, h("h3", {}, "Modèles les plus coûteux"), tableau(["rang", "modèle", "coût"], P[C.noms.cout].slice(0, 6).map((x, i) => [i + 1, x[0], microsEnEuros(x[1], 2)]), { numeriques: [0, 2] })),
      h("div", {}, h("h3", {}, "Applications qui dépensent le plus"), tableau(["rang", "application", "coût"], P[C.noms.apps].slice(0, 6).map((x, i) => [i + 1, x[0], microsEnEuros(x[1], 2)]), { numeriques: [0, 2] }))));
  montrer();
};

// --- laboratoire ----------------------------------------------------------------------------------------
ECRANS.laboratoire = (racine) => {
  const L = D.laboratoire, zone = h("div", {});
  const LIEUX = ["Redis : marqueur d'appel en cours", "Redis : budget engagé par cet appel", "Cassandra : appels_par_id", "Cassandra : appels_par_application_jour"];
  const montrer = (point) => {
    const a = L.arrets.find((x) => x.point === point);
    zone.replaceChildren(h("p", { class: "note", style: "margin:0" }, `${a.point} : ${a.description}.`), panneau(a.panneau),
      tableau(["où", "après l'arrêt", "après la réconciliation"], LIEUX.map((l, i) => [l, a.avant[i], a.apres[i]])),
      ...a.actions.map((x) => h("div", { class: "verdict ok", style: "margin-top:12px" }, `Réconciliation : ${x.replaceAll(" → ", ", donc ")} (${fr(a.duree_ms)} ms).`)),
      h("p", { class: "note" }, `Contrôle après coup : écarts de catalogue ${a.ecarts.catalogue}, budgets en désaccord ${a.ecarts.budgets}, réservations en attente ${a.ecarts.appels_en_cours}.`));
  };
  const B = L.budget, servis = B.appels.filter((x) => x.accepte);
  const jauge = (Lg) => {
    const gauche = 8, droite = 16, H = 70, plafond = B.plafond / 1e6, max = plafond * 1.06;
    const x = (v) => gauche + (Lg - gauche - droite) * v / max;
    const svg = s("svg", { width: Lg, height: H, class: "trace", role: "img" });
    let base = B.depense / 1e6;
    svg.append(s("rect", { x: x(0), y: 14, width: x(base) - x(0), height: 26, fill: GRIS, "data-bulle": `déjà engagé avant l'essai\n${euros(base)}` }));
    B.appels.forEach((c, i) => { if (!c.accepte) return; const v = c.cout_micros / 1e6;
      svg.append(s("rect", { x: x(base) + 2, y: 14, width: Math.max(1, x(base + v) - x(base) - 2), height: 26, fill: SERIES[0], "data-bulle": `appel ${i + 1}, servi\n${euros(v)}` })); base += v; });
    svg.append(s("line", { x1: x(plafond), x2: x(plafond), y1: 6, y2: 48, stroke: ENCRE, "stroke-width": 2 }),
      s("text", { x: x(plafond), y: 64, "text-anchor": "end", fill: ENCRE, "font-size": 12 }, `plafond ${euros(plafond)}`),
      s("text", { x: x(0), y: 64, fill: ENCRE_2, "font-size": 12 }, "0"));
    return svg;
  };
  racine.append(h("h2", { class: "titre", style: "margin-top:0" }, "Arrêt entre deux écritures"),
    h("p", { class: "note", style: "margin:0 0 14px" }, "Un appel écrit dans cet ordre : réservation du budget (Redis), intention (Cassandra), appel du fournisseur, journal (Cassandra), solde (Redis). On a arrêté la passerelle à chacun des points intermédiaires, regardé chaque base, puis lancé la réconciliation."),
    segments("Point d'arrêt", L.arrets.map((a) => [a.point, a.point]), L.arrets[1].point, montrer), zone,
    h("h2", { class: "titre" }, "Appels simultanés sur un budget"),
    h("p", { class: "note", style: "margin:0" }, "Une équipe de laboratoire reçoit un reliquat qui couvre deux appels. On envoie huit appels au même instant : la réservation sous WATCH / MULTI / EXEC doit en refuser assez pour que le plafond ne soit jamais dépassé."),
    chiffres([["Plafond (Cassandra)", microsEnEuros(B.plafond)], ["Déjà engagé avant", microsEnEuros(B.depense)], ["Coût maximal d'un appel", microsEnEuros(B.estimation)],
      ["Appels servis", `${servis.length} sur ${B.appels.length}`]]),
    graphe("Budget de l'équipe après les appels simultanés", `${servis.length} appels servis, ${B.appels.length - servis.length} refusés faute de budget ; le trait marque le plafond`, jauge,
      [["déjà engagé", GRIS], ["appels servis", SERIES[0]]]),
    h("div", { class: "grille-2" },
      tableau(["appel", "verdict", "tentatives", "coût réel"], B.appels.map((c, i) => [i + 1, c.accepte ? "servi" : `refusé : ${motif(c.motif)}`, c.tentatives, c.accepte ? microsEnEuros(c.cout_micros) : "—"]), { numeriques: [0, 2] }),
      tableau(["base", "donnée", "valeur", "contrôle"], [["Redis", "engagé après le solde", microsEnEuros(B.engage), B.engage <= B.plafond ? "≤ plafond" : "dépassement"],
        ["Cassandra", "dépense consignée", microsEnEuros(B.consigne), B.consigne === B.engage ? "= Redis" : "≠ Redis"],
        ["Redis", "réservations en attente", String(B.en_attente), B.en_attente ? "à réconcilier" : "aucune"]], { base: 0 })),
    h("p", { class: "note" }, "Tentatives : passages par WATCH … EXEC ; une transaction annulée parce qu'un autre appel a modifié le budget entre-temps est relue et rejouée. Le coût réel est inférieur au coût réservé : le solde rend la différence au budget."));
  montrer(L.arrets[1].point);
};

// --- traces d'agents ------------------------------------------------------------------------------------
ECRANS.traces = (racine) => {
  const Tr = D.traces, zone = h("div", {});
  const COUL = { etape: SERIES[0], llm: SERIES[1], outil: SERIES[2], agent: SERIES[3] };
  const NOM_DU_TYPE = { etape: "étape", llm: "appel de modèle", outil: "outil", agent: "agent" };
  const gantt = (spans) => (L) => {
    const etiquette = Math.min(330, Math.max(...spans.map((x, i) => (`${String(i + 1).padStart(2, "0")} ${x.branche}${x.nom}`).length)) * 7.4 + 12);
    const droite = 22, ligne = 26, H = spans.length * ligne + 34;
    const fin = Math.max(...spans.map((x) => x.debut + x.duree)), ticks = graduations(fin, 6);
    const x = (v) => etiquette + (L - etiquette - droite) * v / ticks[ticks.length - 1];
    const svg = s("svg", { width: L, height: H, class: "trace", role: "img" });
    const g = s("g", { class: "grille" }), a = s("g", { class: "axe" });
    for (const t of ticks) { g.append(s("line", { x1: x(t), x2: x(t), y1: 0, y2: H - 26 })); a.append(s("text", { x: x(t), y: H - 8, "text-anchor": "middle" }, `${fr(t)} ms`)); }
    svg.append(g, a);
    spans.forEach((sp, i) => {
      const yc = i * ligne + ligne / 2 + 2;
      svg.append(s("text", { x: etiquette - 10, y: yc + 4, "text-anchor": "end", "font-family": "Overpass Mono, monospace", "font-size": 11.5, fill: ENCRE }, `${String(i + 1).padStart(2, "0")} ${sp.branche}${sp.nom}`),
        s("rect", { x: x(sp.debut), y: yc - 6, width: Math.max(2, x(sp.debut + sp.duree) - x(sp.debut)), height: 12, rx: 2, fill: COUL[sp.type], opacity: sp.statut === "ok" ? 1 : 0.45,
          "data-bulle": `${NOM_DU_TYPE[sp.type]} ${sp.nom}${sp.acteur ? `, ${sp.acteur}` : ""}\n${fr(sp.duree)} ms, statut ${sp.statut}${sp.erreur ? `\n${sp.erreur}` : ""}${sp.type === "llm" ? `\n${fr(sp.tokens)} tokens, ${fr(sp.cout_micros)} µ€` : ""}` }));
      if (sp.statut !== "ok") svg.append(s("text", { x: x(sp.debut + sp.duree) + 6, y: yc + 4, fill: STATUTS.erreur, "font-size": 12 }, "✕"));
    });
    return svg;
  };
  const montrer = (k) => {
    const e = Tr.executions[k], b = e.bilan;
    const detail = (sp) => sp.erreur || (sp.type === "llm" ? `${fr(sp.tokens)} tokens, ${fr(sp.cout_micros)} µ€` : sp.documents ? `${sp.documents} document${sp.documents === "1" ? "" : "s"}` : "");
    const avecTexte = e.spans.filter((sp) => sp.entree || sp.sortie);
    const texte = h("div", {});
    const choisir = (i) => { const sp = avecTexte[i]; texte.replaceChildren(h("p", {}, h("strong", {}, "Entrée : "), sp.entree || "—"), h("p", {}, h("strong", {}, "Sortie : "), sp.sortie || "—")); };
    zone.replaceChildren(
      chiffres([["Spans", b.spans], ["Appels de modèle", b.llm], ["Appels d'outils", b.outils], ["Échecs", b.erreurs], ["Coût", `${fr(b.cout_micros)} µ€`], ["Durée", `${fr(b.duree_ms / 1000, 2)} s`]]),
      graphe("Chronologie de l'exécution", "ms depuis le début ; les spans en échec sont pâles et marqués d'une croix", gantt(e.spans), Object.entries(COUL).map(([t, c]) => [NOM_DU_TYPE[t], c])),
      tableau(["span", "type", "acteur", "ms", "statut", "détail"], e.spans.map((sp) => [sp.branche + sp.nom, NOM_DU_TYPE[sp.type], sp.acteur, fr(sp.duree), sp.statut, detail(sp)]),
        { numeriques: [3], arbre: 0, classe: (l) => (l[4] !== "ok" ? "echec" : null) }),
      avecTexte.length ? h("div", {}, h("h3", {}, "Entrée et sortie d'un span"),
        segments(null, avecTexte.map((sp, i) => [i, `${NOM_DU_TYPE[sp.type]} ${sp.nom}`]), 0, choisir), texte) : null);
    if (avecTexte.length) choisir(0);
  };
  const outils = h("div", {});
  const montrerOutil = (o) => outils.replaceChildren(tableau(["heure", "statut", "ms", "erreur"], Tr.derniers[o].map((l) => [l[0], l[1], fr(l[2]), l[3]]), { numeriques: [2], classe: (l) => (l[1] !== "ok" ? "echec" : null) }));
  racine.append(segments("Exécution enregistrée", Tr.executions.map((e, i) => [i, e.objet]), 0, montrer),
    h("pre", { class: "requete mono", style: "white-space:pre-wrap;margin:0 0 8px" }, "SELECT * FROM spans_par_session WHERE session_id = ?      -- Cassandra : spans terminés\nHGETALL aiguilleur:trace:<session>:ouverts             -- Redis : spans en cours"),
    zone, h("h2", { class: "titre" }, "Outils du jour"),
    h("div", { class: "grille-2" },
      h("div", {}, h("p", { class: "note", style: "margin:0 0 8px" }, "Redis : classement des outils du jour, avec la durée cumulée et les échecs."),
        tableau(["outil", "appels", "durée moyenne ms", "échecs", "taux d'échec"], Tr.outils.map((l) => [l.outil, fr(l.appels), fr(l.duree_moyenne_ms, 1), fr(l.erreurs), `${fr(100 * l.erreurs / l.appels)} %`]), { numeriques: [1, 2, 3, 4] })),
      h("div", {}, segments("Derniers appels de l'outil (Cassandra : spans_par_outil_jour)", Tr.outils.map((l) => [l.outil, l.outil]), Tr.outils[0].outil, montrerOutil), outils)));
  montrer(0); montrerOutil(Tr.outils[0].outil);
};

// --- essais de charge -----------------------------------------------------------------------------------
ECRANS.charge = (racine) => {
  if (!D.charge) { racine.append(h("p", {}, "Aucune mesure enregistrée.")); return; }
  const M = D.charge.mesures, NOMS = { miss: "sans réutilisation", mixte: "trafic mixte", hit: "tout en cache" };
  const clients = [...new Set(M.map((x) => x.clients))].sort((a, b) => a - b);
  let processus = Math.max(...M.map((x) => x.travailleurs)), charge = "miss";
  const zone = h("div", {});
  const montrer = () => {
    const choix = M.filter((x) => x.travailleurs === processus), lignes = choix.filter((x) => x.charge === charge).sort((a, b) => a.clients - b.clients);
    const val = (c, k, champ) => (choix.find((x) => x.charge === c && x.clients === k) || {})[champ] || 0;
    zone.replaceChildren(h("div", { class: "grille-2" },
      graphe(`Appels servis par seconde, ${processus} processus`, "selon le nombre de clients simultanés",
        courbes(clients, Object.entries(NOMS).map(([c, nom], i) => ({ nom, couleur: SERIES[i], valeurs: clients.map((k) => val(c, k, "debit_par_s")) })),
          { format: (v) => fr(v), formatBulle: (v) => `${fr(v)} appels/s`, nomX: "clients " }), Object.values(NOMS).map((n, i) => [n, SERIES[i]])),
      graphe(`Durée dans la passerelle (ms), ${NOMS[charge]}`, "hors attente du fournisseur, selon le nombre de clients",
        courbes(clients, [["50e centile", "passerelle_p50_ms", "#9cc3f0"], ["95e centile", "passerelle_p95_ms", "#4f8fdc"], ["99e centile", "passerelle_p99_ms", "#1f5fae"]]
          .map(([nom, champ, couleur]) => ({ nom, couleur, valeurs: clients.map((k) => val(charge, k, champ)) })), { formatBulle: (v) => `${fr(v, 2)} ms`, nomX: "clients " }),
        [["50e centile", "#9cc3f0"], ["95e centile", "#4f8fdc"], ["99e centile", "#1f5fae"]])),
      tableau(["clients", "appels/s", "client p95 (ms)", "passerelle p50", "p95", "p99", "cache", "refus", "erreurs"],
        lignes.map((l) => [l.clients, fr(l.debit_par_s), fr(l.client_p95_ms, 2), fr(l.passerelle_p50_ms, 2), fr(l.passerelle_p95_ms, 2), fr(l.passerelle_p99_ms, 2), `${fr(100 * l.part_cache, 1)} %`, l.refus, l.erreurs]),
        { numeriques: [0, 1, 2, 3, 4, 5, 6, 7, 8] }));
  };
  const m = D.charge.machine, total = M.reduce((a, x) => a + x.requetes, 0);
  racine.append(h("div", { class: "commandes" },
    segments("Serveur", [...new Set(M.map((x) => x.travailleurs))].sort().map((t) => [t, `${t} processus`]), processus, (t) => { processus = t; montrer(); }),
    segments("Charge", Object.entries(NOMS), charge, (c) => { charge = c; montrer(); })), zone,
    h("p", { class: "note" }, `Mesures du ${m.date} : ${fr(total)} requêtes, ${m.processeur}, ${m.coeurs_logiques} cœurs logiques, Python ${m.python}. Clients, serveur et bases partagent ce poste : au-delà de 16 clients, le débit est une borne basse.`));
  montrer();
};

aller();
})();
