#!/usr/bin/env node
// Captures d'écran de l'interface Streamlit, dans Chrome sans fenêtre (protocole DevTools).
//
//   node outils/capture_web.mjs --scenario scripts/sessions/interface.json --groupe 08_interface
//
// Le scénario est une liste d'étapes JSON, jouées dans l'ordre :
//   {"aller": "console"}                                  ouvre http://127.0.0.1:8501/console
//   {"cliquer": "Envoyer"}                                bouton, onglet ou option dont le texte commence ainsi
//   {"saisir": {"champ": "Requête", "texte": "…"}}        remplace le contenu d'une zone de texte
//   {"attendre": 3000}                                    millisecondes, puis jusqu'à ce que la page ne bouge plus
//   {"attendre": 3000, "calme": false}                    millisecondes seulement (page qui se rafraîchit seule)
//   {"touche": "Escape"}                                  une touche (Escape, Enter, Tab)
//   {"capture": "Titre de la capture"}                    image de toute la page (NNN_titre.png)
// Dans un texte, {heure} est remplacé par l'heure courante (une requête neuve à chaque rejeu).
// Rien n'est installé : Chrome est piloté par le WebSocket intégré à Node (22 ou plus).

import { spawn } from "node:child_process";
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const RACINE = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const args = Object.fromEntries(process.argv.slice(2).reduce((paires, a, i, t) =>
  a.startsWith("--") ? [...paires, [a.slice(2), t[i + 1]]] : paires, []));
const URL_DE_BASE = args.url ?? "http://127.0.0.1:8501";
const LARGEUR = Number(args.largeur ?? 1440), HAUTEUR = Number(args.hauteur ?? 900), ECHELLE = Number(args.echelle ?? 1.5);
const DOSSIER = join(RACINE, "captures", args.groupe ?? "08_interface");
const NAVIGATEUR = args.navigateur ?? "google-chrome";
const PORT = 9300 + Math.floor(Math.random() * 500);

const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const slug = (t) => t.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
  .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 50);
const heure = () => new Date().toLocaleTimeString("fr-FR");

// --- Chrome et le protocole DevTools -------------------------------------------------------------

const profil = mkdtempSync(join(tmpdir(), "capture-web-"));
const chrome = spawn(NAVIGATEUR, ["--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profil}`,
  "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", "--lang=fr-FR",
  `--window-size=${LARGEUR},${HAUTEUR}`, "about:blank"], { stdio: "ignore" });

async function adresseDeLaPage() {
  for (let i = 0; i < 100; i++) {
    try {
      const pages = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
      const page = pages.find((p) => p.type === "page");
      if (page) return page.webSocketDebuggerUrl;
    } catch { /* pas encore prêt */ }
    await pause(100);
  }
  throw new Error("Chrome ne répond pas");
}

const ws = new WebSocket(await adresseDeLaPage());
await new Promise((ok, ko) => { ws.onopen = ok; ws.onerror = ko; });
let compteur = 0;
const enAttente = new Map(), auxEvenements = [];
ws.onmessage = (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && enAttente.has(msg.id)) {
    const { ok, ko } = enAttente.get(msg.id);
    enAttente.delete(msg.id);
    msg.error ? ko(new Error(msg.error.message)) : ok(msg.result);
  } else if (msg.method) auxEvenements.forEach((f) => f(msg));
};
const cdp = (method, params = {}) => new Promise((ok, ko) => {
  const id = ++compteur;
  enAttente.set(id, { ok, ko });
  ws.send(JSON.stringify({ id, method, params }));
});
const evaluer = async (expression) =>
  (await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true })).result.value;

await cdp("Page.enable");
await cdp("Runtime.enable");
await cdp("Emulation.setFocusEmulationEnabled", { enabled: true });   // sans fenêtre, la page n'a pas le focus clavier
const metriques = (hauteur) => cdp("Emulation.setDeviceMetricsOverride",
  { width: LARGEUR, height: hauteur, deviceScaleFactor: ECHELLE, mobile: false });
await metriques(HAUTEUR);

// --- attendre que la page ait fini de se calculer (Streamlit, ou une page dont le <main> se remplit) ---

async function attendreLeCalme(maximum = 60000) {
  const debut = Date.now();
  let dernier = "", depuis = Date.now();
  while (Date.now() - debut < maximum) {
    const etat = await evaluer(`(() => {
      const statut = document.querySelector('[data-testid="stStatusWidget"]');
      return JSON.stringify({
        enCours: !!statut && /running|stop/i.test(statut.innerText),
        perime: document.querySelectorAll('[data-stale="true"]').length,
        squelettes: document.querySelectorAll('[data-testid="stSkeleton"]').length,
        texte: (document.querySelector('[data-testid="stMain"]') ?? document.querySelector("main"))?.innerText.length ?? -1 });
    })()`);
    const e = JSON.parse(etat);
    if (e.enCours || e.perime || e.squelettes || e.texte < 0 || etat !== dernier) { dernier = etat; depuis = Date.now(); }
    else if (Date.now() - depuis > 1200) return;
    await pause(200);
  }
}

// --- gestes de l'utilisateur ---------------------------------------------------------------------

async function centreDe(selecteurJs) {
  const position = await evaluer(`(() => { const el = ${selecteurJs}; if (!el) return null;
    el.scrollIntoView({ block: "center" }); const r = el.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
  if (!position) throw new Error(`élément introuvable : ${selecteurJs}`);
  return position;
}

async function clic({ x, y }) {
  for (const type of ["mouseMoved", "mousePressed", "mouseReleased"])
    await cdp("Input.dispatchMouseEvent", { type, x, y, button: "left", clickCount: 1 });
}

async function touche(key, code, keyCode) {
  for (const type of ["keyDown", "keyUp"])
    await cdp("Input.dispatchKeyEvent", { type, key, code, windowsVirtualKeyCode: keyCode });
}

const TOUCHES = { Escape: 27, Enter: 13, Tab: 9 };

const visibleQuiCommencePar = (texte) => `[...document.querySelectorAll('button, [role="tab"], label, summary')]
  .filter((el) => el.offsetParent !== null && el.innerText.trim().startsWith(${JSON.stringify(texte)}))
  .sort((a, b) => a.innerText.length - b.innerText.length)[0]`;

async function cliquer(texte) {
  await clic(await centreDe(visibleQuiCommencePar(texte)));
  await pause(300);
  await attendreLeCalme();
}

async function saisir({ champ, texte }) {
  const selecteur = `document.querySelector('textarea[aria-label=${JSON.stringify(champ)}], input[aria-label=${JSON.stringify(champ)}]')`;
  const valeur = texte.replaceAll("{heure}", heure());
  await clic(await centreDe(selecteur));
  await evaluer(`${selecteur}.focus(), ${selecteur}.select()`);
  await cdp("Input.insertText", { text: valeur });
  if (await evaluer(`${selecteur}.value`) !== valeur)
    throw new Error(`saisie refusée dans le champ « ${champ} »`);
  await touche("Tab", "Tab", 9);                       // Streamlit valide la saisie quand le champ perd le focus
  await pause(300);
  await attendreLeCalme();
}

async function aller(chemin) {
  const charge = new Promise((ok) => auxEvenements.push((m) => m.method === "Page.loadEventFired" && ok()));
  await cdp("Page.navigate", { url: `${URL_DE_BASE}/${chemin}` });
  await charge;
  await pause(800);
  await attendreLeCalme();
}

// --- captures ------------------------------------------------------------------------------------

function prochainNumero() {
  if (!existsSync(DOSSIER)) return 1;
  const numeros = readdirSync(DOSSIER).map((f) => /^(\d{3})_/.exec(f)?.[1]).filter(Boolean).map(Number);
  return Math.max(0, ...numeros) + 1;
}

async function capturer(titre, chemin) {
  mkdirSync(DOSSIER, { recursive: true });
  await evaluer(`document.querySelector('[data-testid="stMain"]')?.scrollTo(0, 0), window.scrollTo(0, 0)`);
  const hauteur = await evaluer(`Math.ceil(Math.max(
    document.querySelector('[data-testid="stMainBlockContainer"]')?.getBoundingClientRect().bottom ?? 0,
    document.querySelector('[data-testid="stSidebarContent"]')?.scrollHeight ?? 0,
    document.querySelector('[data-testid="stMain"]') ? 0 : document.documentElement.scrollHeight - 24) + 24)`);
  await metriques(Math.max(HAUTEUR, hauteur));
  await pause(600);
  const { data } = await cdp("Page.captureScreenshot", { format: "png" });
  await metriques(HAUTEUR);
  const numero = prochainNumero(), nom = `${String(numero).padStart(3, "0")}_${slug(titre)}.png`;
  writeFileSync(join(DOSSIER, nom), Buffer.from(data, "base64"));
  const index = join(DOSSIER, "INDEX.md");
  if (!existsSync(index))
    writeFileSync(index, "# Captures\n\n| N° | Date | Titre | Commande | Durée | Code | Fichiers |\n|---|---|---|---|---|---|---|\n");
  const quand = new Date().toLocaleString("fr-FR").replace(",", "");
  appendFileSync(index, `| ${nom.slice(0, 3)} | ${quand} | ${titre.replaceAll("|", "/")} | navigateur : \`${URL_DE_BASE}/${chemin}\` | — | — | ${nom} |\n`);
  console.log(`capture : ${relative(process.cwd(), join(DOSSIER, nom))}`);
}

// --- le scénario ---------------------------------------------------------------------------------

let page = "";
try {
  const etapes = JSON.parse(readFileSync(resolve(args.scenario), "utf8"));
  for (const e of etapes) {
    if (e.aller !== undefined) { page = e.aller; await aller(page); }
    else if (e.cliquer) await cliquer(e.cliquer);
    else if (e.saisir) await saisir(e.saisir);
    else if (e.attendre) { await pause(e.attendre); if (e.calme !== false) await attendreLeCalme(e.attendre + 30000); }
    else if (e.touche) { await touche(e.touche, e.touche, TOUCHES[e.touche]); await pause(300); }
    else if (e.capture) await capturer(e.capture, page);
  }
} catch (erreur) {
  console.error(`capture_web : ${erreur.message}`);
  process.exitCode = 1;
} finally {
  ws.close();
  chrome.kill();
  await pause(300);
  rmSync(profil, { recursive: true, force: true });
}
