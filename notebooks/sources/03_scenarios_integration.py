# %% [markdown]
# # 3. Scénarios d'intégration : les deux bases dans la même action
#
# Chaque scénario de ce notebook fait travailler Redis et Cassandra dans un même enchaînement
# métier, puis montre ce que chaque base contient. Les scénarios sont des fonctions du module
# `aiguilleur.scenarios` ; la ligne de commande les lance de la même façon (`./aiguilleur scenario S4`).
# Chacun remet en place ce qu'il a modifié : on peut les rejouer dans n'importe quel ordre.
#
# ## Qui garde quoi
#
# | Donnée | Référence (source de vérité) | Copie ou dérivé | Synchronisation | Si la copie est perdue ou en retard |
# |---|---|---|---|---|
# | catalogue des modèles | Cassandra `modeles` | Redis : fiches (HASH) et index (SET, ZSET) | écriture Cassandra puis Redis, à chaque changement | reconstruit depuis Cassandra ; en retard : ancien tarif appliqué (S6) |
# | applications, clés d'API | Cassandra `applications`, `cles_api` | Redis : profil (HASH) et modèles autorisés (SET), 5 min | Cache-Aside ; suppression du profil à chaque modification | relu dans Cassandra ; en retard : au plus 5 min (S7) |
# | journal des appels | Cassandra, quatre tables | Redis : derniers appels (LIST), classements (ZSET), compteurs (HASH) | écrits après le journal, dans une transaction | affichage seulement ; classements reconstruits depuis l'usage consolidé |
# | budget du mois | Cassandra : plafond dans `equipes`, dépense = somme du journal | Redis : plafond et montant engagé (HASH) | réservation avant l'appel, solde après | recalculé depuis le journal (S10) |
# | quota, suspensions, verrous | Redis seulement | — | — | repartent de zéro : écart borné à une fenêtre |
# | réponses en cache | Redis seulement (le texte d'origine est dans Cassandra 7 jours) | — | génération par modèle | le fournisseur est sollicité à nouveau |
# | sessions d'agents | Redis : état vivant ; Cassandra : étapes et résumé | — | résumé réécrit à chaque étape | la session est close ; ses étapes restent dans Cassandra |
#
# Règle générale : Cassandra a raison. Tout ce que Redis contient de durable se recalcule à
# partir de Cassandra ; ce que Redis est seul à connaître (quota, cache, suspension) peut être perdu
# sans perte d'information métier.
#
# ## L'ordre des écritures d'un appel
#
# 1. Redis : réservation du coût maximal sur le budget, et marqueur d'appel en cours (une transaction) ;
# 2. Cassandra : ligne d'intention `en_cours` dans `appels_par_id` (durée de vie de 24 h) ;
# 3. appel du fournisseur ;
# 4. Cassandra : journal (tables de consultation d'abord, `appels_par_id` en dernier) ;
# 5. Redis : solde du budget, retrait du marqueur, classements, compteurs, flux (une transaction).
#
# Il n'existe pas de transaction commune aux deux bases. Cet ordre est choisi pour qu'un arrêt à
# n'importe quel point laisse une trace suffisante pour réparer (scénario S9).

# %%
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd().parent / "src"))

from aiguilleur import scenarios
from aiguilleur.connexions import ouvrir
from aiguilleur.services import synchronisation

ctx = ouvrir()
def controle(moment: str) -> None:
    etat = synchronisation.verifier(ctx)
    print(f"{moment} : {len(etat['catalogue'])} écart de catalogue · {len(etat['budgets'])} budget en désaccord · "
          f"{len(etat['appels_en_cours'])} réservation en attente")


controle("Avant de commencer")

# %% [markdown]
# ## S1. Un appel de bout en bout
#
# **Besoin.** Une application envoie une requête. La passerelle doit vérifier sa clé, son quota,
# son droit au modèle et le budget de son équipe, appeler le fournisseur, puis garder une trace
# durable. Les contrôles doivent coûter quelques millisecondes ; la trace doit survivre à tout.
#
# **Répartition.** Tous les contrôles se font dans Redis. Cassandra n'est lue que si le profil de
# la clé n'est pas en cache (schéma Cache-Aside), et n'est écrite que pour le journal.

# %%
scenarios.s1(ctx)

# %% [markdown]
# **Interprétation.** Le premier appel lit Cassandra une fois, pour le profil, puis le met en cache
# pour cinq minutes. Le second ne lit plus Cassandra du tout : il n'y fait que les écritures du
# journal. Le tableau « État des deux bases » montre la même information vue des deux côtés : la
# ligne du journal et ses copies dans Cassandra ; le budget soldé, le compteur de quota et le flux
# des derniers appels dans Redis.
#
# Deux détails de la trace. Le budget est réservé avant l'appel au coût maximal possible
# (opération « WATCH … EXEC »), puis soldé au coût réel : c'est ce qui permet de refuser un
# appel avant de l'avoir payé. Et si la mise en cache du profil paraît lente (quelques dizaines de
# millisecondes), c'est la première écriture Redis après une période de repos : elle paie
# l'écriture du journal AOF sur disque (mesuré dans `./aiguilleur etude D3`).
#
# **Interruption.** Si la passerelle s'arrête après la lecture Cassandra et avant la mise en cache,
# rien n'est perdu : l'appel suivant refait la lecture. Les arrêts au milieu des écritures sont
# l'objet du scénario S9.
#
# ## S2. La même requête une seconde fois
#
# **Besoin.** Ne pas payer deux fois une réponse identique, tout en gardant un journal complet.
#
# **Répartition.** La réponse réutilisable est dans Redis (STRING avec durée de vie). L'appel servi
# par le cache est tout de même consigné dans Cassandra, avec le statut `cache` et un coût nul.

# %%
scenarios.s2(ctx)

# %% [markdown]
# **Interprétation.** Le second appel s'arrête à la cinquième opération : ni réservation de budget,
# ni fournisseur. Il est consigné (le journal reste la liste complète des appels acceptés) et
# compte dans le quota, mais pas dans le budget. Seule une requête strictement identique et
# déterministe (température 0) est réutilisée : le tableau 4 montre trois variations qui ne le
# sont pas.
#
# L'invalidation (tableau 5) touche les deux bases : la nouvelle version du modèle est écrite dans
# Cassandra, puis un compteur de génération est incrémenté dans Redis. Comme la génération entre
# dans l'empreinte de la requête, les anciennes réponses ne sont plus jamais demandées.
#
# **Interruption.** Si l'arrêt survient entre l'écriture Cassandra et l'`INCR` Redis, le modèle a
# changé de version mais ses anciennes réponses restent servies, au plus pendant leur durée de vie
# (une heure). Relancer l'opération corrige l'écart : elle peut être rejouée sans danger.
#
# ## S3. Rafale au-delà du quota
#
# **Besoin.** Faire respecter « N appels par minute » sous forte concurrence, sans rien écrire de
# durable pour un appel refusé.
#
# La fenêtre est ramenée à dix secondes pour que la démonstration tienne dans le notebook ; le
# scénario attend le début d'une fenêtre pour que tous les appels tombent dans la même.

# %%
scenarios.s3(ctx)

# %% [markdown]
# **Interprétation.** Quarante appels partent en même temps ; trente exactement sont servis. Le
# compteur Redis vaut 40 (il compte les tentatives), Cassandra ne reçoit que 30 lignes. Un appel
# refusé coûte deux lectures et deux incréments dans Redis, et rien dans Cassandra.
#
# **Interruption.** Le compteur est incrémenté avant tout le reste. Si la passerelle s'arrête juste
# après, l'appel est compté sans avoir été servi : l'application perd une unité de quota pour la
# fenêtre en cours. C'est le sens prudent : on ne peut pas dépasser le quota à cause d'une panne.
#
# ## S4. Appels simultanés sur le reliquat d'un budget
#
# **Besoin.** Ne jamais dépasser le budget mensuel d'une équipe, même quand plusieurs appels
# arrivent ensemble alors qu'il ne reste presque rien.
#
# **Répartition.** Le plafond de référence est dans Cassandra (`equipes`). La décision se prend
# dans Redis, sur un HASH qui porte le plafond et le montant engagé, sous `WATCH`/`MULTI`/`EXEC`.
# Le scénario utilise une équipe de laboratoire dont le reliquat couvre deux appels, pas trois.

# %%
scenarios.s4(ctx)

# %% [markdown]
# **Interprétation.** Deux appels sur huit sont servis. Le montant engagé « au plus fort » (deux
# réservations au coût maximal) reste sous le plafond, et après le solde, Redis et le journal
# Cassandra donnent exactement la même dépense. Le dernier tableau force l'entrelacement de deux
# clients pour montrer le mécanisme : la transaction du client qui a lu une valeur périmée est
# annulée, il relit et décide sur la valeur à jour.
#
# La réservation porte sur le coût maximal de l'appel : un appel peut donc être refusé alors
# que son coût réel serait passé. C'est le prix d'une garantie stricte ; le reliquat est rendu au
# solde.
#
# **Interruption.** Entre la réservation et le solde, le budget reste engagé. Le marqueur d'appel
# en cours, écrit dans la même transaction que la réservation, permet de la retrouver (S9).
#
# ## S5. Session d'agents
#
# **Besoin.** Un débat entre douze agents enchaîne 36 appels dans une même session. Il faut suivre
# l'état en direct (étapes, tokens, coût), garder les derniers échanges, relire ensuite le
# déroulement complet dans l'ordre, et oublier une session abandonnée.
#
# **Répartition.** L'état vivant est dans Redis : HASH (compteurs), LIST (derniers échanges), ZSET
# (sessions actives), avec une durée de vie repoussée à chaque étape. Le déroulement complet est
# dans Cassandra : une partition par session, triée par ordre chronologique.

# %%
scenarios.s5(ctx)

# %% [markdown]
# **Interprétation.** Le tableau 3 compare trois sources : le HASH Redis, le résumé de session et
# la somme des 36 lignes d'étapes dans Cassandra. Les trois donnent le même nombre d'étapes, de
# tokens et le même coût. Redis ne garde que six échanges ; Cassandra garde tout.
#
# Une session se termine de deux façons : fermeture explicite (suppression immédiate), ou abandon
# (expiration après un délai sans activité). Dans les deux cas l'appel suivant est refusé, et les
# étapes restent lisibles dans Cassandra.
#
# **Interruption.** Si l'arrêt survient entre le journal Cassandra et la mise à jour Redis, le
# HASH a une étape de retard sur Cassandra. La réconciliation rejoue la mise à jour Redis de
# l'appel en suspens ; le résumé Cassandra est de toute façon réécrit à l'étape suivante.
#
# ## S6. Changement de tarif, désactivation d'un modèle
#
# **Besoin.** L'administrateur change un tarif : les appels suivants doivent être facturés au
# nouveau prix, les anciens garder leur coût, et la recherche par prix rester juste.
#
# **Répartition.** Le tarif existe à cinq endroits : deux tables Cassandra, la fiche Redis, l'index
# de prix et un index combiné par tâche. Cassandra est écrite d'abord, Redis ensuite.

# %%
scenarios.s6(ctx)

# %% [markdown]
# **Interprétation.** Après le changement, les cinq copies sont d'accord et le nouvel appel est
# facturé au nouveau tarif. L'ancien appel garde son coût : le coût est une donnée écrite dans
# le journal au moment de l'appel, pas recalculée à la lecture.
#
# **Interruption (tableau 3).** L'arrêt est simulé entre les deux bases : Cassandra porte le nouveau
# tarif, Redis l'ancien. La passerelle, qui lit Redis, facture à l'ancien prix. C'est l'incohérence
# la plus coûteuse du projet, puisqu'elle touche la facturation. La vérification compare les deux
# bases champ par champ et score par score, liste les écarts, et la réconciliation reconstruit
# fiches et index depuis Cassandra en une transaction. L'ordre « Cassandra d'abord » garantit que
# la référence n'est jamais en retard sur sa copie : un écart se répare toujours dans le même sens.
#
# La désactivation (tableau 4) montre l'effet d'un index sur le routage : le modèle désactivé
# quitte l'index des actifs, le choix automatique en prend un autre, et une demande explicite est
# servie par un modèle de repli.
#
# ## S7. Révocation d'une clé
#
# **Besoin.** Une clé compromise doit être refusée immédiatement.
#
# **Répartition.** Le statut de la clé est dans Cassandra ; la passerelle lit sa copie en cache dans
# Redis. La révocation écrit Cassandra, puis supprime le profil du cache.

# %%
scenarios.s7(ctx)

# %% [markdown]
# **Interprétation.** Dans le cas normal, l'appel qui suit la révocation ne trouve plus le profil
# en cache, relit Cassandra, et il est refusé. Le profil « révoquée » est lui-même mis en cache :
# les refus suivants ne coûtent plus de lecture Cassandra.
#
# **Interruption (tableau 2).** Si la suppression du profil dans Redis n'a pas lieu, la clé révoquée
# reste acceptée jusqu'à l'expiration du profil. La durée de vie du cache est donc la borne
# supérieure de l'incohérence : cinq minutes en configuration normale. C'est un réglage : une
# durée courte réduit la fenêtre de risque et augmente les lectures Cassandra. L'expérience 5
# mesure cette fenêtre.
#
# ## S8. Panne d'un fournisseur
#
# **Besoin.** Si le fournisseur du modèle demandé échoue, servir l'appel avec un modèle de repli ;
# après plusieurs échecs, cesser de solliciter ce fournisseur pendant un moment.
#
# **Répartition.** La santé des fournisseurs est un état éphémère : compteur d'échecs et clé de
# suspension à durée de vie, dans Redis. Le journal Cassandra garde la liste des essais de chaque
# appel.

# %%
scenarios.s8(ctx)

# %% [markdown]
# **Interprétation.** Les trois premiers appels essaient le fournisseur en panne, échouent, et sont
# servis par le modèle de repli. Au troisième échec la suspension est posée ; le quatrième appel ne
# sollicite plus le fournisseur suspendu (la trace le montre : un `TTL`, puis le suivant). Après la
# réparation, la suspension court jusqu'à son terme puis se lève seule.
#
# Cassandra garde le modèle demandé, le modèle qui a servi et la liste des essais : c'est ce qui
# permet d'analyser l'incident après coup (requêtes Q9 et Q10 du notebook 1). Quand tous les
# fournisseurs échouent, l'appel est consigné en `erreur`, à coût nul, et sa réservation de budget
# est rendue.
#
# **Interruption.** L'état de santé n'existe que dans Redis. S'il est perdu, le fournisseur en panne
# est réessayé, échoue trois fois, et il est suspendu à nouveau : l'écart se corrige de lui-même.
#
# ## S9. Arrêt brutal au milieu d'un appel
#
# **Besoin.** La passerelle peut s'arrêter à n'importe quel moment. Aucune dépense ne doit rester
# sans trace, aucune réservation ne doit rester bloquée.
#
# Le scénario arrête la passerelle à chacun des cinq points situés entre deux écritures, regarde
# ce qui reste dans chaque base, puis lance la réconciliation.

# %%
scenarios.s9(ctx)

# %% [markdown]
# **Interprétation.** La réconciliation part des marqueurs d'appels en cours dans Redis : ils
# désignent les appels dont le solde n'a pas eu lieu. Pour chacun, elle lit Cassandra pour savoir
# jusqu'où l'appel était allé :
#
# | Arrêt | Ce que dit Cassandra | Décision |
# |---|---|---|
# | après la réservation | aucune ligne | l'appel n'a pas eu lieu : la réservation est rendue |
# | après l'intention, ou après la réponse du fournisseur | ligne `en_cours` seulement | issue inconnue : consigné `interrompu`, au coût réservé |
# | pendant le journal | ligne `en_cours`, et ligne complète dans la table de consultation | le journal est terminé avec les données déjà écrites |
# | après le journal | ligne `ok` | seul le solde Redis manquait : il est rejoué |
#
# Trois choix rendent cela possible. Le marqueur est écrit dans la même transaction que la
# réservation, et retiré dans la même transaction que le solde : sa présence signifie exactement
# « pas encore soldé ». Le journal écrit `appels_par_id` en dernier : tant que cette ligne dit
# `en_cours`, le journal n'est pas terminé. Enfin toutes les écritures Cassandra sont des
# remplacements sous la même clé primaire : les refaire ne change rien.
#
# Quand l'issue est inconnue (le fournisseur a peut-être été payé), l'appel est compté au coût
# maximal réservé. On préfère surestimer une dépense que l'oublier.
#
# **Limites.** La réconciliation de cette démonstration traite tous les marqueurs, y compris ceux
# d'appels encore en vol ; en service elle ne doit prendre que les marqueurs plus anciens que la
# durée maximale d'un appel (option `--age`), faute de quoi un appel lent serait soldé deux fois.
# Et si Redis est perdu en même temps, les marqueurs le sont aussi : c'est alors la durée de vie de
# 24 heures de la ligne d'intention qui évite qu'elle reste indéfiniment, et le budget est
# recalculé depuis le journal (S10).
#
# ## S10. Redis redémarre à vide
#
# **Besoin.** Savoir ce que l'on perd si Redis perd ses données, et vérifier que le service repart
# seul.

# %%
scenarios.s10(ctx)

# %% [markdown]
# **Interprétation.** L'appel qui arrive sur un Redis vide est servi sans intervention : le profil
# est relu dans Cassandra, le catalogue et ses index sont reconstruits, le budget du mois est
# recalculé à partir du journal. Cet appel est plus lent que les autres, surtout à cause du
# recalcul du budget, qui relit un mois de journal ; l'expérience 6 compare ce recalcul avec la
# lecture de la table d'usage consolidé.
#
# Le tableau 3 dresse la liste de ce qui est réellement perdu : sessions en cours, réponses en
# cache, compteurs de quota, suspensions, compteurs d'affichage. Rien de durable : chaque perte a
# une conséquence bornée et se corrige d'elle-même. C'est la vérification concrète de la règle
# « Cassandra a raison ».
#
# ## S11. Effacer les données d'une application
#
# **Besoin.** Supprimer tout ce que la passerelle garde d'une application, dans les deux bases.

# %%
scenarios.s11(ctx)

# %% [markdown]
# **Interprétation.** Six appels donnent lieu à plusieurs dizaines de requêtes de suppression : un
# appel existe dans quatre tables, et trois d'entre elles ne sont pas rangées par application. Il
# faut donc lire la partition du jour pour connaître les identifiants, puis supprimer chaque copie
# par sa clé. Le modèle dénormalisé rend les lectures rapides et les suppressions coûteuses.
#
# Côté Redis, le profil et les modèles autorisés sont supprimés, les sessions fermées, et le budget
# engagé de l'équipe est recalculé à partir du journal restant, pour que les deux bases restent
# d'accord.
#
# **Interruption.** La partition `(application, jour)` est supprimée en dernier : tant qu'elle
# existe, elle contient la liste de ce qu'il reste à effacer, et l'opération peut être relancée.
# Dans Cassandra, les suppressions laissent des marqueurs (*tombstones*) jusqu'à la compaction :
# un effacement massif pèse temporairement sur les lectures des partitions touchées.
#
# ## Contrôle final

# %%
controle("Après les onze scénarios")
ctx.fermer()
