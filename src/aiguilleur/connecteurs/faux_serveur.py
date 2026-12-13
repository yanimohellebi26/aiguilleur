"""Faux fournisseur local : il parle les deux protocoles (Chat Completions et Messages) sans rien facturer.

Il sert aux tests et aux démonstrations des connecteurs : la passerelle fait un vrai appel HTTP, avec
une vraie clé à vérifier et une vraie durée, mais vers 127.0.0.1. Il peut aussi répondre lentement
ou en erreur, pour montrer le repli.

    ./aiguilleur faux-fournisseur --port 9100 --latence 150
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..empreintes import compter_tokens

CLE_DE_DEMONSTRATION = "cle-locale-de-demonstration"


def _dernier_message(messages: list[dict]) -> str:
    for message in reversed(messages or []):
        if message.get("role") == "user":
            contenu = message.get("content")
            return contenu if isinstance(contenu, str) else json.dumps(contenu, ensure_ascii=False)
    return ""


class FauxFournisseur(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, cle: str = CLE_DE_DEMONSTRATION, latence_ms: int = 0, statut: int = 200,
                 bavard: bool = False):
        super().__init__(("127.0.0.1", port), _Requete)
        self.cle, self.latence_ms, self.statut, self.bavard = cle, latence_ms, statut, bavard
        self.recus: list[dict] = []          # corps des requêtes reçues (les tests les relisent)

    @property
    def adresse(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def demarrer(self) -> "FauxFournisseur":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def arreter(self) -> None:
        self.shutdown()
        self.server_close()


class _Requete(BaseHTTPRequestHandler):
    server: FauxFournisseur
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):           # noqa: A002 — signature imposée
        if self.server.bavard:
            print(f"  faux fournisseur · {self.command} {self.path} · {args[1] if len(args) > 1 else ''}", flush=True)

    def _repondre(self, statut: int, corps: dict) -> None:
        donnees = json.dumps(corps, ensure_ascii=False).encode()
        self.send_response(statut)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)

    def do_POST(self):                               # noqa: N802 — nom imposé par http.server
        longueur = int(self.headers.get("Content-Length") or 0)
        try:
            corps = json.loads(self.rfile.read(longueur) or b"{}")
        except ValueError:
            return self._repondre(400, {"error": {"message": "JSON illisible"}})
        self.server.recus.append(corps)
        anthropic = self.path.rstrip("/").endswith("/messages")
        cle = self.headers.get("x-api-key") if anthropic else (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        if cle != self.server.cle:
            return self._repondre(401, {"error": {"message": "clé refusée par le fournisseur local"}})
        if self.server.latence_ms:
            time.sleep(self.server.latence_ms / 1000)
        if self.server.statut >= 400:
            return self._repondre(self.server.statut, {"error": {"message": "surcharge simulée du fournisseur local"}})
        question = _dernier_message(corps.get("messages", []))
        texte = f"Réponse du fournisseur local ({corps.get('model')}) à : {question[:80]}"
        entree = sum(compter_tokens(str(m.get("content", ""))) for m in corps.get("messages", []))
        entree += compter_tokens(str(corps.get("system", "")))
        sortie = compter_tokens(texte)
        if anthropic:
            return self._repondre(200, {"id": "msg_local", "type": "message", "role": "assistant", "model": corps.get("model"),
                                        "content": [{"type": "text", "text": texte}], "stop_reason": "end_turn",
                                        "usage": {"input_tokens": entree, "output_tokens": sortie}})
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._repondre(404, {"error": {"message": f"chemin inconnu : {self.path}"}})
        return self._repondre(200, {"id": "chatcmpl-local", "object": "chat.completion", "created": int(time.time()),
                                    "model": corps.get("model"),
                                    "choices": [{"index": 0, "message": {"role": "assistant", "content": texte},
                                                 "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": entree, "completion_tokens": sortie,
                                              "total_tokens": entree + sortie}})
