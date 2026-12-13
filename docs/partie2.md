# Aiguilleur, partie 2

La partie 1 (le projet du cours) est figée : archive `../Aiguilleur_partie1.zip`, rapport
`rapport/rapport.pdf`. La partie 2 ouvre la passerelle à de vraies applications, avec une API au
format d'OpenAI, des connecteurs vers de vrais fournisseurs, des traces d'agents et des essais de
charge. Elle reprend le même code, les deux mêmes bases et les mêmes règles ; le traitement d'un
appel est celui de la partie 1.

| N° | Extension | État |
|---|---|---|
| E1 | API compatible avec celle d'OpenAI, connecteurs vers de vrais fournisseurs | fait |
| E3 | Traces d'agents : l'arbre des étapes, des appels de modèle et des appels d'outils | fait |
| E4 | Essais de charge : débit, durée ajoutée, réutilisation | fait, chiffres dans `resultats/` |
| E2 | Hémicycle 12 à travers la passerelle | côté Aiguilleur, prêt ; reste à faire côté Hémicycle |
| E10 | Interface complète et mise en ligne | site de relecture en ligne ; application en direct prête, comptes à ouvrir |

Tests : 90, tous réussis (38 pour la partie 1, 52 nouveaux).

## E1. API compatible avec celle d'OpenAI

### Lancer le serveur

```bash
./aiguilleur serveur                      # http://127.0.0.1:8400, un processus
./aiguilleur serveur --travailleurs 4     # quatre processus uvicorn
```

Le port par défaut est 8400 (8000 reste libre pour d'autres services). Le serveur n'écoute que sur
127.0.0.1, sauf `--hote`.

Une application existante se branche en changeant deux réglages de son client : l'adresse de base
et la clé.

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8400/v1", api_key="oct_assistant-support_457fd0535b4214e3")
reponse = client.chat.completions.create(
    model="aquilon-moyen", temperature=0,
    messages=[{"role": "user", "content": "Comment changer mon adresse de facturation ?"}])
print(reponse.choices[0].message.content)
```

Avec curl : `scripts/sessions/api_openai.sh`, capturé dans `captures/09_api_openai/`.
`./aiguilleur cle --app <application>` donne la clé de démonstration d'une application du jeu de
données.

### Points d'entrée

| Méthode | Chemin | Rôle |
|---|---|---|
| POST | `/v1/chat/completions` | appel de modèle ; flux SSE si `stream: true` |
| GET | `/v1/models` | modèles autorisés pour la clé, plus `auto` et `auto/<tâche>` |
| POST | `/v1/sessions` | ouvre une session d'agent, renvoie son identifiant |
| DELETE | `/v1/sessions/<id>` | ferme la session |
| POST | `/v1/traces/<session>/spans` | spans terminés envoyés par l'application (E3) |
| GET | `/v1/traces/<session>` | arbre de la trace, en JSON |
| GET | `/sante` | état des deux bases |

La clé passe dans `Authorization: Bearer <clé>` (ou `x-api-key`). Chaque requête suit le même
traitement que `./aiguilleur appel` : profil de la clé, quota, session, choix du modèle, cache,
réservation du budget, intention, fournisseur avec repli, journal, solde.

#### Requête

`model` nomme un modèle du catalogue ; `auto` prend le moins cher des modèles
autorisés pour la tâche, et `auto/resume` (ou une autre tâche) précise la tâche. Le champ
`metadata` porte ce qu'Aiguilleur sait utiliser en plus : `tache`, `session_id`, `acteur` et
`span_parent`. Quand `temperature` est absente, elle vaut 1 comme chez OpenAI. Le cache ne sert
qu'à température 0. `max_tokens` ou `max_completion_tokens` vaut 512 par défaut.

#### Réponse

Le corps habituel (`choices`, `usage`) et un objet `aiguilleur` : identifiant de l'appel
dans le journal (le même que dans `appels_par_id`), verdict (`servi` ou `cache`), fournisseur, coût,
durée passée dans la passerelle, essais successifs, quota et budget restants. Les en-têtes
`x-aiguilleur-appel` et `x-aiguilleur-verdict` répètent l'essentiel.

#### Erreurs

Elles suivent le format d'OpenAI (`error.message`, `type`, `code`) et portent le motif de la passerelle :

| Motif | HTTP | `code` |
|---|---|---|
| clé absente, inconnue ou révoquée | 401 | `invalid_api_key`, `cle_revoquee` |
| modèle non autorisé | 403 | `modele_non_autorise` |
| modèle inconnu | 404 | `model_not_found` |
| quota dépassé | 429 | `rate_limit_exceeded`, avec `Retry-After` |
| budget épuisé | 429 | `insufficient_quota` |
| session close | 409 | `session_close` |
| aucun modèle pour la tâche, requête mal formée | 400 | `aucun_modele`, `invalid_value`… |
| tous les fournisseurs de la chaîne ont échoué | 503 | `fournisseurs_indisponibles` |

#### Limites

L'API ne prend pas en charge les appels d'outils (`tools`) ni `n` > 1 : une requête qui en demande
reçoit une erreur 400. Le flux SSE envoie le texte en un seul morceau, parce que les fournisseurs
répondent d'un bloc, mais sous la forme qu'attendent les clients.

### Connecteurs vers de vrais fournisseurs

Le fournisseur simulé reste celui par défaut. Un fournisseur réel ne sert que si trois conditions
sont réunies :

1. il est décrit dans un fichier de réglages (`config/connecteurs.exemple.toml` sert de modèle) ;
2. ce fichier est désigné par `AIGUILLEUR_CONNECTEURS` (ou `./aiguilleur serveur --connecteurs`) ;
3. sa clé est dans la variable que nomme le fichier, par exemple `AIGUILLEUR_CLE_OPENAI`.

Les variables usuelles (`OPENAI_API_KEY`…) ne sont jamais lues : une clé présente dans le shell
pour un autre projet ne déclenche donc aucun appel payant. Un fournisseur décrit mais sans clé
reste inscrit au catalogue. Ses appels échouent avec « clé absente », et la passerelle passe au
modèle de secours.

Deux protocoles couvrent les fournisseurs utiles :

| Protocole | Fournisseurs | Appel |
|---|---|---|
| `openai` (Chat Completions) | OpenAI, Mistral, DeepSeek, Groq, OpenRouter, Gemini (point d'accès compatible) | `POST {adresse}/chat/completions`, `Authorization: Bearer` |
| `anthropic` (Messages) | Anthropic | `POST {adresse}/messages`, `x-api-key`, `anthropic-version` ; les messages `system` passent dans le champ `system` |

Les tokens comptés sont ceux que renvoie le fournisseur (`usage`) ; s'il n'en renvoie pas, ils
sont estimés. La durée de l'appel est mesurée, puis retranchée de la durée de la passerelle,
comme l'attente simulée de la partie 1. Les échecs (clé absente, délai dépassé, réponse 4xx ou
5xx, réponse illisible) deviennent des messages courts dans la trace et le journal. La clé n'y
figure jamais ; un test le vérifie.

```bash
./aiguilleur connecteurs lister --fichier config/connecteurs.toml        # clé présente ou absente, tarifs
./aiguilleur connecteurs inscrire --fichier config/connecteurs.toml --app hemicycle
./aiguilleur cle --app hemicycle --nouvelle                               # clé neuve, affichée une fois
```

L'inscription écrit les fournisseurs et les modèles dans Cassandra, puis dans Redis (fiche et
index), et autorise les applications nommées. Elle refuse un modèle sans tarif, parce que la
passerelle ne peut pas réserver un budget sans prix. Les clés de démonstration du jeu de données
se recalculent à partir de la graine : elles sont publiques. Une application branchée sur de vrais
modèles doit donc recevoir une clé neuve.

#### Essais sans dépense

`./aiguilleur faux-fournisseur` lance sur 127.0.0.1:9100 un serveur qui
parle les deux protocoles, vérifie la clé, et peut répondre lentement ou en erreur
(`--latence`, `--statut 503`). `config/connecteurs.demo.toml` y branche deux modèles, un par
protocole. La démonstration (captures 004 à 007 de `09_api_openai`) montre un appel sans clé qui
se replie sur un modèle simulé, puis des appels réels au serveur local, par la ligne de commande et
par l'API : une requête au format d'OpenAI y est servie par le fournisseur au protocole Messages.
Les tests font la même chose avec un faux serveur sur un port libre : les deux protocoles, une clé
refusée (401), une panne (503), un délai dépassé, un serveur injoignable.

## E3. Traces d'agents

Une exécution d'agent est une session de la passerelle. Chaque unité de travail est un span :
l'agent lui-même, une étape, un appel de modèle, un appel d'outil. Un span a un parent (sauf la
racine), un acteur, un début, une durée, un statut et, pour un appel de modèle, l'identifiant de
l'appel dans le journal.

### Modélisation

Les deux nouvelles tables suivent la méthode de la partie 1 : une table par question, la clé de
partition donnée par la question.

| N° | Question | Table | Clé |
|---|---|---|---|
| Q14 | Relire l'arbre complet d'une exécution | `spans_par_session` | K = `session_id` ; C = `span_id` (timeuuid du début) ASC |
| Q15 | Appels d'un outil sur une journée, les plus récents d'abord | `spans_par_outil_jour` | K = (`outil`, `jour`) ; C = `span_id` DESC |

- L'arbre se lit en une requête, sur une seule partition, dans l'ordre des débuts. Il se reconstruit
  côté client à partir de `parent_id`. Une partition compte quelques dizaines à quelques centaines
  de spans : sa taille est bornée par l'exécution elle-même.
- Un span est écrit une fois, quand il se termine, avec sa durée. Rien n'est mis à jour ensuite. Les
  spans en cours ne vivent que dans Redis, dans un HASH `…:trace:<session>:ouverts` qui associe à
  chaque `span_id` un résumé JSON. Le HASH porte la durée de vie d'une session et disparaît quand le
  dernier span se termine.
- L'entrée et la sortie d'un span sont écrites avec `USING TTL`, comme le texte des appels dans la
  partie 1 (7 jours). Les autres colonnes, dont la structure de l'arbre, n'ont pas de durée de vie.
- `spans_par_outil_jour` copie les spans d'outil : elle répond à « quel outil échoue, lequel est
  lent », sans parcourir les sessions.
- Dans Redis, trois ZSET par jour comptent les appels, la durée cumulée et les échecs de chaque
  outil (`…:classement:outils:<jour>`, `outils_ms`, `outils_erreurs`), comme les classements de la
  partie 1. Les trois mises à jour et le retrait du span ouvert partent dans une même transaction.

Un appel de modèle fait dans une session tracée devient un span `llm`, écrit par la passerelle
elle-même à la fin du traitement : modèle servi, tokens, coût, verdict, identifiant de l'appel. Le
span existe aussi quand l'appel est refusé (statut `refuse`, motif dans `erreur`). Les appels hors
trace ne changent pas : aucun span n'est écrit, et les chemins de la partie 1 restent identiques
(un test le vérifie).

### Côté application

En Python, dans le même processus :

```python
traceur = Traceur(ctx, session_id, "agent-onboarding")
with traceur.span("agent", "agent-support", acteur="orchestrateur"):
    with traceur.etape("chercher dans la documentation", acteur="chercheur"):
        with traceur.outil("recherche_documentaire", entree=question) as s:
            s.sortie = ...
        traceur.appeler(passerelle, Demande(cle, prompt, tache="resume"))
```

Par l'API, une application dans un autre langage ouvre une session (`POST /v1/sessions`), passe
`metadata.session_id` et `metadata.span_parent` à ses appels de modèle, et envoie ses propres spans
une fois terminés :

```json
POST /v1/traces/<session>/spans
{"spans": [
  {"span_id": "…", "type": "agent", "nom": "seance", "debut": "2026-12-13T10:00:00Z", "duree_ms": 4000, "acteur": "president"},
  {"span_id": "…", "parent_id": "…", "type": "etape", "nom": "tour 1", "debut": "2026-12-13T10:00:01Z", "fin": "2026-12-13T10:00:03Z"},
  {"parent_id": "…", "type": "outil", "nom": "recherche_web", "debut": 1797152401.5, "duree_ms": 300, "statut": "erreur", "erreur": "HTTP 429"}
]}
```

`type` vaut `agent`, `etape`, `llm` ou `outil`. Il faut aussi `debut` et soit `duree_ms`, soit
`fin`. Les autres champs sont facultatifs : `span_id` (un timeuuid, sinon il est créé), `parent_id`,
`acteur`, `statut` (`ok`, `erreur`, `refuse`), `erreur`, `modele`, `tokens`, `cout_eur`, `entree`,
`sortie`, `attributs`. Une session n'est lisible et modifiable qu'avec une clé de l'application qui
l'a ouverte.

### Agent de démonstration, commandes, interface

`simulation/agent.py` traite un ticket de support avec quatre rôles : orchestrateur, chercheur,
rédacteur et relecteur. Il appelle trois outils simulés. `lire_compte` échoue une fois sur trois
environ, après un délai de 200 ms, et l'agent réessaie jusqu'à trois fois. Le contrôle qualité
renvoie parfois la réponse à reprendre. Les appels de modèle passent par la passerelle.

```bash
./aiguilleur agent                       # une exécution et l'arbre de sa trace
./aiguilleur agent --executions 10 --bilan
./aiguilleur trace [<session>]           # sans identifiant : la dernière session du jour
./aiguilleur outils --outil lire_compte  # palmarès du jour (Redis), derniers appels (Cassandra)
```

L'écran « Traces d'agents » de l'interface montre le bilan de l'exécution et un diagramme de Gantt
coloré par type de span (les échecs y sont marqués). On y trouve aussi l'arbre sous forme de tableau,
l'entrée et la sortie d'un span, et les outils du jour. Un bouton y lance l'agent de démonstration.
Captures : `captures/10_traces/`. La capture 005 montre la partition dans cqlsh, le classement des
échecs et les spans en cours dans redis-cli, pendant une exécution.

## E4. Essais de charge

```bash
./aiguilleur charge                      # profil complet : une dizaine de minutes
./aiguilleur charge --profil rapide      # trois niveaux de clients, un processus, 3 s par mesure
./aiguilleur charge --figures            # refait les figures depuis resultats/charge_mesures.csv
```

### Protocole

- Banc à part : keyspace `aiguilleur_charge`, base Redis 13, préfixe `charge`, petit jeu de données
  (graine 7), supprimés à la fin. Une équipe au budget large et une application au quota large :
  aucune mesure ne bute sur un refus.
- Le serveur est `./aiguilleur serveur`, lancé à part avec 1 puis 4 processus uvicorn. Les modèles
  simulés répondent sans attendre. Le temps mesuré est donc celui de HTTP, de la passerelle et des
  deux bases, sans le fournisseur.
- Chaque client est un processus, avec sa propre connexion HTTP gardée ouverte et sa propre clé
  d'API. Il envoie ses requêtes en boucle fermée : la suivante part quand la réponse est arrivée.
  Les mesures se font à 1, 2, 4, 8, 16 et 32 clients.
- Trois charges :
  - « miss » : questions toutes différentes, température 0,7, rien n'est réutilisable ;
  - « hit » : la même question à température 0, tout vient du cache après le premier appel ;
  - « mixte » : 500 questions tirées selon une loi de Zipf d'exposant 1,1, 70 % à température 0.

  Chaque mesure a son propre jeu de questions, si bien que le cache part vide.
- Une mesure dure 10 s, dont 2 s d'échauffement écartées.
- Relevés :
  - appels servis par seconde ;
  - durée vue par le client (l'aller-retour HTTP complet) ;
  - durée dans la passerelle (`passerelle_ms`, hors attente du fournisseur), aux 50e, 95e et
    99e centiles ;
  - part servie par le cache ;
  - refus et erreurs.

Le code est dans `src/aiguilleur/experiences/charge.py` (protocole en tête du fichier) et
`charge_client.py`. Les fichiers produits :

- `resultats/charge_mesures.csv`, une ligne par mesure ;
- `resultats/charge_resume.md`, chiffres retenus et tableau ;
- `resultats/charge_machine.json`, poste et versions ;
- trois figures dans `resultats/figures/charge_*.png`.

### Résultats

Mesures du 13 décembre 2026, profil complet : 36 mesures, 193 762 requêtes, sans refus ni erreur.
Le détail est dans `resultats/charge_resume.md`.

| Ce qu'on mesure | Valeur |
|---|---|
| Durée dans la passerelle, un client, sans réutilisation (p50 / p95 / p99) | 6,91 / 9,25 / 10,55 ms |
| Même chose, réponse servie par le cache | 4,18 / 6,20 / 7,36 ms |
| Aller-retour HTTP complet, un client, sans réutilisation, p95 | 10,38 ms |
| Débit, 1 processus, sans réutilisation | 200 à 220 appels/s à partir de 2 clients |
| Débit, 4 processus, sans réutilisation | 1 102 appels/s (8 clients) |
| Débit, 4 processus, tout en cache | 2 037 appels/s (32 clients) |
| Part servie par le cache, trafic mixte | 54,3 % avec 1 client ; 68,7 % avec 32 clients |

![Débit](../resultats/figures/charge_debit.png)

![Durée vue par le client](../resultats/figures/charge_latence_client.png)

![Durée dans la passerelle](../resultats/figures/charge_duree_passerelle.png)

Sans réutilisation, un appel passe par les dix étapes : contrôles dans Redis, intention puis journal
dans Cassandra, solde dans Redis. Il faut environ 7 ms par appel, et un processus plafonne vers
210 appels par seconde. Une réponse prise dans le cache saute la réservation du budget, l'intention et
le fournisseur ; il reste le journal. Elle est servie en 4 ms. Avec 4 processus, le débit sans réutilisation passe à 1 100 appels/s ; au-delà
de 8 clients, il baisse, et le 95e centile monte (81 ms dans la passerelle à 32 clients), parce que
clients, serveur et bases se disputent les mêmes cœurs. En trafic mixte, la part servie par le cache
croît avec le nombre de requêtes envoyées pendant la mesure : les questions fréquentes de la loi de
Zipf sont dans le cache plus tôt.

Une première mesure complète, faite juste avant sur le même poste, donnait 2 030 appels/s au
maximum, et 6,27 / 8,54 / 9,75 ms dans la passerelle pour un client sans réutilisation. Sa sortie est
dans `captures/00_mise_au_point/` (capture 153) ; elle a été refaite parce que ses lignes ne tenaient
pas dans la largeur du terminal. L'écart entre les deux mesures donne une idée de leur précision :
quelques dixièmes de milliseconde sur les durées à un client, quelques pour cent sur les débits.

### Limites

Clients, serveur, Cassandra et Redis tournent sur le même portable (16 cœurs logiques), avec un
navigateur et un éditeur ouverts. Au-delà de 16 clients, ils se disputent les processeurs : le
débit mesuré est alors une borne basse. Cassandra et Redis n'ont qu'un nœud chacun. Ces chiffres
valent pour ce poste et pour un fournisseur qui répond instantanément ; avec un vrai modèle, la
durée de l'appel est dominée par le fournisseur (des centaines de millisecondes à plusieurs
secondes), et la passerelle n'en ajoute qu'une petite part.

## E2. Hémicycle 12 à travers la passerelle

Hémicycle 12 appelle plusieurs fournisseurs par LiteLLM. Côté Aiguilleur, tout est prêt pour le
brancher : l'API compatible, les sessions, les acteurs, les traces et les connecteurs.

### Branchement prévu

Pour chaque appel de LiteLLM :

```python
litellm.completion(
    model="openai/<modèle du catalogue>",          # ou "openai/auto/raisonnement"
    api_base="http://127.0.0.1:8400/v1",
    api_key=os.environ["AIGUILLEUR_CLE"],          # clé neuve de l'application hemicycle
    messages=messages,
    extra_body={"metadata": {"session_id": seance, "acteur": f"commissaire-{n:02d}", "span_parent": tour}},
)
```

- une session Aiguilleur par séance (`POST /v1/sessions` au début, `DELETE` à la fin) ;
- un acteur par commissaire ; un span `etape` par tour, envoyé par `POST /v1/traces/<séance>/spans` ;
- les 36 appels d'une séance se retrouvent dans `appels_par_session` (coût et durée par
  commissaire) et dans l'arbre de la trace.

### Reste à faire

- Côté Hémicycle 12 :
  - une option qui fait passer les appels par Aiguilleur, l'appel direct restant possible ;
  - l'ouverture et la fermeture de la session ;
  - l'envoi des spans de tour.

  Le dépôt d'Hémicycle 12 n'a pas été modifié pendant ce travail.
- Décrire dans `config/connecteurs.toml` les modèles réellement utilisés par Hémicycle, avec leurs
  tarifs.
- Enregistrer une séance réelle (payante), puis permettre de la relire sans clé d'API. Il faudra
  ajouter un mode de rejeu : un connecteur qui sert les réponses enregistrées.
- Une vue « par commissaire » dans l'interface : coût, tokens, durée.

## E10. Interface complète et mise en ligne

L'interface Streamlit couvre maintenant les deux parties. Deux écrans s'ajoutent : une vue
d'ensemble (architecture, trois mesures, contenu des deux bases) et les essais de charge. La
console, le laboratoire et la vue d'ensemble dessinent le trajet de l'appel sur un panneau de poste
d'aiguillage (`src/aiguilleur/vitrine/panneau.py`), où chaque étape prend la couleur de la base qui
la sert. Captures : `captures/13_interface/`.

Le site de relecture (<https://aiguilleur-indol.vercel.app>) rejoue ces écrans à partir d'une
exécution enregistrée, sans serveur ni base. `docs/mise_en_ligne.md` explique comment il est
enregistré, construit et publié, et ce qu'il faut pour mettre en ligne l'application elle-même.

Le trafic enregistré pour le site a révélé un défaut. L'attente des fournisseurs simulés était
comptée sur un seul compteur, partagé par tous les fils : avec six clients simultanés, chaque appel
retranchait aussi l'attente des autres, et la médiane du « temps dans la passerelle » sortait à
-1 424 ms. Le compteur est maintenant tenu fil par fil (un test le vérifie), et la médiane mesurée
est de 8 ms. Les essais de charge n'étaient pas touchés : leurs modèles répondent sans attendre.

## Décisions qui attendent l'utilisateur

- Les fournisseurs réels à activer, et leurs clés. Aucune clé n'est configurée et aucun appel
  payant n'a été fait.
- Les tarifs des modèles réels, laissés vides dans `config/connecteurs.exemple.toml`. Ils se
  relèvent sur les grilles publiques, en euros par million de tokens ; sans tarif, l'inscription
  refuse le modèle.
- Le budget d'une séance payante d'Hémicycle 12, à enregistrer pour E2.
- La mise en ligne de l'application elle-même : ouvrir des comptes Astra DB, Redis Cloud et
  Streamlit Community Cloud, et créer un dépôt GitHub (sans `PLAN.md`), que Streamlit Community
  Cloud exige. Tout se branche par variables d'environnement (`docs/mise_en_ligne.md`). Le site de
  relecture, lui, est en ligne.

## Captures

| Groupe | Contenu |
|---|---|
| `09_api_openai` | journal du serveur ; appels curl (succès, cache, 401, 403, flux) ; quota dépassé (429) ; faux fournisseur ; inventaire et inscription des connecteurs ; repli sans clé puis appels réels ; requête OpenAI servie par le protocole Messages |
| `10_traces` | tables ajoutées ; arbre d'une exécution ; dix exécutions ; outils du jour ; traces dans cqlsh et redis-cli ; écran de l'interface |
| `11_charge` | essais de charge, profil complet |
| `12_tests` | suite complète des tests |
| `13_interface` | interface Streamlit, tous les écrans des parties 1 et 2 |
| `14_site` | site de relecture : enregistrement, construction, console de Chrome, écrans servis en local, largeur d'un téléphone |
| `15_mise_en_ligne` | publication sur Vercel, codes HTTP et contrôle du contenu, écrans du site publié |
| `16_tests` | suite complète des tests après l'interface et le site |

Les essais intermédiaires sont dans `captures/00_mise_au_point/` (137 à 277).
