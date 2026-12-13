// Ouvre une page dans Chrome sans écran et affiche les erreurs de sa console, les ressources en échec
// (Log.entryAdded) et un échec de chargement de la page elle-même. Rien d'affiché : page propre.
import { spawn } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
const url = process.argv[2];
const chrome = spawn("google-chrome", ["--headless=new", "--remote-debugging-port=9339", `--user-data-dir=${mkdtempSync(join(tmpdir(), "aiguilleur-chrome-"))}`, "about:blank"], { stdio: "ignore" });
await new Promise((r) => setTimeout(r, 1500));
const cibles = await (await fetch("http://127.0.0.1:9339/json")).json();
const ws = new WebSocket(cibles.find((c) => c.type === "page").webSocketDebuggerUrl);
let id = 0; const envoyer = (method, params = {}) => ws.send(JSON.stringify({ id: ++id, method, params }));
ws.onmessage = (m) => { const d = JSON.parse(m.data);
  if (d.method === "Runtime.exceptionThrown") console.log("EXCEPTION", d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text);
  if (d.id === 3 && d.result?.errorText) console.log("PAGE", d.result.errorText, url);
  if (d.method === "Log.entryAdded" && d.params.entry.level === "error") console.log("RESSOURCE", d.params.entry.text, d.params.entry.url ?? "");
  if (d.method === "Runtime.consoleAPICalled") console.log("console", d.params.type, d.params.args.map((a) => a.value ?? a.description).join(" ")); };
ws.onopen = () => { envoyer("Runtime.enable"); envoyer("Page.enable"); envoyer("Page.navigate", { url }); envoyer("Log.enable"); };
setTimeout(() => { chrome.kill(); process.exit(0); }, 5000);
