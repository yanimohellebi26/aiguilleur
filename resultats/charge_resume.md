# Essais de charge de l'API (partie 2, E4)

Mesures du 2026-12-13 16:49 UTC, profil « complet ». Protocole : docstring de `src/aiguilleur/experiences/charge.py` et `docs/partie2.md`. Tableau complet : `charge_mesures.csv`.

Poste : AMD Ryzen 7 7840HS w/ Radeon 780M Graphics, 16 cœurs logiques, Linux 7.0.0-43-generic, Python 3.13.2, uvicorn 0.56.0. Cassandra et Redis sur le même poste, un nœud chacun.

## Chiffres retenus

- Débit maximal : 2 037 appels servis par seconde (charge « hit », 4 processus, 32 clients).
- Durée passée dans la passerelle, un client, sans réutilisation : 6,91 ms au 50e centile, 9,25 ms au 95e, 10,55 ms au 99e (aller-retour HTTP complet : 10,38 ms au 95e centile).
- Part des appels servie par le cache, trafic mixte, un client : 54,3 % (70 % des requêtes à température 0, 500 questions, loi de Zipf).
- Requêtes envoyées pendant les mesures : 193 762, sans refus ni erreur.

## Par configuration

| charge | processus | clients | appels/s | client p50 | client p95 | client p99 | passerelle p50 | passerelle p95 | passerelle p99 | cache |
|---|--:|--:|--:|--:|--:|--:|--:|--:|--:|--:|
| miss | 1 | 1 | 124 | 7,86 | 10,38 | 11,82 | 6,91 | 9,25 | 10,55 | 0,0 % |
| miss | 1 | 2 | 210 | 9,35 | 11,37 | 12,27 | 8,17 | 10,03 | 10,95 | 0,0 % |
| miss | 1 | 4 | 220 | 17,82 | 22,04 | 24,09 | 15,71 | 19,54 | 22,08 | 0,0 % |
| miss | 1 | 8 | 214 | 36,61 | 48,77 | 57,62 | 31,67 | 43,11 | 49,95 | 0,0 % |
| miss | 1 | 16 | 204 | 77,38 | 108,59 | 127,05 | 66,07 | 93,58 | 109,46 | 0,0 % |
| miss | 1 | 32 | 202 | 165,39 | 233,51 | 255,06 | 139,72 | 197,62 | 224,15 | 0,0 % |
| hit | 1 | 1 | 195 | 5,09 | 7,28 | 8,64 | 4,18 | 6,20 | 7,36 | 100,0 % |
| hit | 1 | 2 | 462 | 3,82 | 7,05 | 8,89 | 3,02 | 5,72 | 7,35 | 100,0 % |
| hit | 1 | 4 | 353 | 11,59 | 14,82 | 16,92 | 9,35 | 12,19 | 13,82 | 100,0 % |
| hit | 1 | 8 | 338 | 23,53 | 29,57 | 32,93 | 18,17 | 23,14 | 25,95 | 100,0 % |
| hit | 1 | 16 | 365 | 44,77 | 55,94 | 62,60 | 33,25 | 39,97 | 44,09 | 100,0 % |
| hit | 1 | 32 | 388 | 83,55 | 103,44 | 121,24 | 62,28 | 72,41 | 90,58 | 100,0 % |
| mixte | 1 | 1 | 156 | 6,08 | 9,11 | 10,74 | 5,27 | 8,07 | 9,62 | 54,3 % |
| mixte | 1 | 2 | 254 | 7,33 | 10,87 | 12,10 | 6,08 | 9,59 | 10,74 | 60,7 % |
| mixte | 1 | 4 | 287 | 12,80 | 19,19 | 21,45 | 10,70 | 17,04 | 19,30 | 61,6 % |
| mixte | 1 | 8 | 291 | 26,09 | 38,81 | 43,41 | 20,95 | 33,82 | 38,21 | 62,9 % |
| mixte | 1 | 16 | 295 | 53,73 | 77,03 | 85,59 | 40,46 | 61,56 | 70,25 | 61,3 % |
| mixte | 1 | 32 | 304 | 107,11 | 137,35 | 155,81 | 81,19 | 105,54 | 118,51 | 63,3 % |
| miss | 4 | 1 | 134 | 7,17 | 9,77 | 11,60 | 6,26 | 8,73 | 10,57 | 0,0 % |
| miss | 4 | 2 | 353 | 6,11 | 7,70 | 9,16 | 5,32 | 6,75 | 7,98 | 0,0 % |
| miss | 4 | 4 | 958 | 3,78 | 6,56 | 8,33 | 3,27 | 5,78 | 7,34 | 0,0 % |
| miss | 4 | 8 | 1 102 | 5,60 | 15,12 | 19,38 | 4,90 | 13,83 | 18,04 | 0,0 % |
| miss | 4 | 16 | 1 088 | 13,15 | 26,30 | 37,21 | 11,72 | 24,75 | 35,74 | 0,0 % |
| miss | 4 | 32 | 898 | 27,11 | 84,64 | 139,15 | 24,49 | 81,24 | 135,56 | 0,0 % |
| hit | 4 | 1 | 190 | 5,02 | 7,24 | 8,34 | 4,13 | 6,09 | 7,18 | 100,0 % |
| hit | 4 | 2 | 516 | 4,13 | 5,05 | 5,84 | 3,40 | 4,22 | 4,89 | 100,0 % |
| hit | 4 | 4 | 1 537 | 2,47 | 3,00 | 4,94 | 2,03 | 2,52 | 4,12 | 100,0 % |
| hit | 4 | 8 | 1 993 | 3,87 | 4,56 | 6,55 | 3,11 | 3,76 | 5,39 | 100,0 % |
| hit | 4 | 16 | 1 972 | 7,90 | 13,16 | 15,06 | 6,27 | 10,46 | 12,09 | 100,0 % |
| hit | 4 | 32 | 2 037 | 13,85 | 26,28 | 29,74 | 10,74 | 18,98 | 21,33 | 100,0 % |
| mixte | 4 | 1 | 155 | 6,20 | 8,85 | 10,63 | 5,29 | 7,88 | 9,50 | 54,2 % |
| mixte | 4 | 2 | 382 | 4,70 | 7,07 | 7,78 | 3,89 | 6,25 | 6,90 | 64,0 % |
| mixte | 4 | 4 | 1 212 | 2,69 | 5,06 | 7,30 | 2,20 | 4,26 | 6,48 | 66,6 % |
| mixte | 4 | 8 | 1 572 | 4,40 | 8,53 | 9,88 | 3,74 | 7,53 | 8,84 | 67,8 % |
| mixte | 4 | 16 | 1 636 | 8,05 | 20,57 | 27,62 | 6,67 | 17,80 | 24,93 | 67,9 % |
| mixte | 4 | 32 | 1 623 | 18,04 | 38,54 | 52,89 | 14,33 | 32,45 | 46,32 | 68,7 % |

Durées en millisecondes. « client » : aller-retour HTTP vu par le client ; « passerelle » : `passerelle_ms` renvoyé par l'API (temps de la passerelle et des deux bases, hors fournisseur).
Avec 4 processus et plus de 16 clients, le débit est une borne basse : clients, serveur et bases se partagent les mêmes cœurs.
