# HotelRates

HotelRates relève les prix des hôtels concurrents, calcule le prix de chaque nuit selon le remplissage, et l'envoie à WuBook.

- **L'automate** (`run.py`) travaille seul : relevés, calcul et envoi, toutes les 10 minutes par défaut.
- **L'interface** (`run_ui.py`) montre les prix, leur historique et l'état de l'automate. Elle sert aussi à choisir la règle d'une nuit, les hôtels suivis et les réglages de l'automate, et à relever des prix tout de suite (page « Récupérer les prix »).

## Démarrer avec Docker

1. Choisir un mot de passe, dans le fichier `.env` :

   ```ini
   UI_PASSWORD = "un long mot de passe"
   ```

2. Lancer l'automate et l'interface :

   ```
   docker compose up -d
   ```

3. Ouvrir http://127.0.0.1:8080

Après un changement de code, la même commande reconstruit l'image et relance les deux.

### Ouvrir l'interface depuis un autre appareil

Par défaut, seule la machine qui l'héberge y a accès. Pour l'ouvrir d'ailleurs, de la façon la plus sûre à la moins sûre :

- un tunnel SSH, sans rien changer au serveur : `ssh -L 8080:127.0.0.1:8080 utilisateur@serveur`, puis http://127.0.0.1:8080 ;
- `UI_HOST` dans `.env`, avec l'adresse Tailscale (ou VPN) de la machine : la connexion est chiffrée ;
- `UI_HOST = "0.0.0.0"` : toutes les adresses de la machine. Le mot de passe circule en clair, à réserver à un réseau local de confiance. Sur un serveur loué, l'interface serait ouverte à tout Internet, même derrière le pare-feu `ufw`, que Docker contourne.

## Où sont les données

| Données | Emplacement |
|---|---|
| Tous les prix relevés, les miens compris, pour 1 à 4 adultes (`prix` vide = aucune offre au relevé, hôtel complet ou fermé) | table `prixhotel` de `data/hotelrates.db` (SQLite) |
| Chambres libres, règle et événement de mes nuits | table `etatnuit` de la même base |
| Règle et note choisies pour une nuit | table `choixnuit` de la même base |
| Demande de mise à jour (bouton de l'interface) | table `demande` de la même base |
| Hôtels : le mien, les concurrents, ceux seulement suivis | table `hotel` de la même base |
| Réglages de l'automate | table `reglages` de la même base |
| Types de chambres WuBook et leur choix « Synchro adulte » | table `typechambre` de la même base |
| Événements (salons, festivals…), jours fériés et vacances scolaires | table `evenement` de la même base |
| Séjours lus dans le PMS et annulations historiques WuBook (sans nom de client) | table `sejourpms` de la même base |
| Prix calculés chaque jour par les stratégies V1 et Prévision | table `prixstrategie` de la même base |
| Journal de l'automate | `data/automate.log` |

**Sauvegarder `data/`** : une nuit passée n'est plus calculée, l'historique est sa seule trace. La page Historique permet aussi de télécharger la base ou un fichier CSV (bouton « Exporter »).

La source `sheet` dans l'historique désigne un prix repris de l'ancien Google Sheet.

### Mise à jour depuis une version précédente

Si `data/hotelrates.db` contient encore les anciennes tables (`prix_concurrents`, `prix_par_adultes`, `mes_prix`), elles sont fusionnées automatiquement au premier démarrage dans `prixhotel` et `etatnuit`, après une copie de sauvegarde `data/hotelrates-avant-fusion-AAAA-MM-JJ-HHMMSS.db`.

Les prix relevés sur Xotelo jusqu'au 27/12/2026 étaient hors taxes. Au premier démarrage, la TVA (10 %) est ajoutée une seule fois à ces prix et à ceux repris de l'ancien Google Sheet, après une copie de sauvegarde `data/hotelrates-avant-tva-<date>.db`.

Au premier démarrage après cette version, les règles et les notes encore présentes dans `etatnuit` pour les nuits à venir sont recopiées dans `choixnuit`. Une règle `non` devient un prix fixe égal au dernier prix envoyé à WuBook pour cette nuit, s'il est connu. Cette reprise n'a lieu qu'une fois.

Une fois tout vérifié, ces copies peuvent être supprimées. Pour revenir en arrière, arrêter les conteneurs et remettre la bonne copie à la place de `data/hotelrates.db`.

### Voir les prix que l'automate enverrait

Sans rien envoyer ni modifier :

```
python -m hotelrates.preview
```

Dans Docker :

```
docker compose run --rm hotelrates python -m hotelrates.preview
```

## Dashboard

Page d'accueil de l'interface (`/`), avec quatre onglets pour **1, 2, 3 et 4 personnes** :

- **Date** : date de la nuit et événement éventuel (note, puis noms des événements et jours fériés).
- **Occupation** : taux d'occupation et chambres libres.
- **Prix actuel WuBook** : mon prix lu dans WuBook, dans le type de chambre choisi page « Synchro WuBook » (si plusieurs types ont le même nombre d'adultes, le moins cher est retenu ; `–` si aucun type n'est choisi).
- **Prix Booking** : mon prix lu sur la page Booking de mon hôtel (offre la moins chère pour ce nombre de personnes, TVA comprise, sans taxe de séjour ; relevé seulement depuis « Récupérer les prix » ; case vide = pas encore relevé, `–` = aucune offre).
- **Prix calculé** : pour 2 personnes, le prix que l'automate envoie à WuBook ; pour 1, 3 et 4 personnes, la même formule appliquée aux concurrents de l'onglet, seulement affichée et jamais envoyée.
- **MAJ** : règle de la nuit (cliquer sur une ligne ouvre le détail de la nuit pour consulter ou modifier la règle).
- **Concurrents** (ou « Tous les hôtels suivis ») : derniers prix publics relevés. Pour 1, 3 et 4 personnes, ils viennent de Xotelo : l'automate relève une nuit toutes les 30 minutes par défaut (environ 2 jours pour couvrir 90 nuits ; fréquence réglable dans « Paramètres » → « Autres paramètres »).

Les flèches indiquent l'écart en euros sur la **période d'évolution** choisie (`12h`, `1j`, `4j`, `1s`, `2s`, `1m`, ou `Tous` depuis le premier relevé).

## Dashboard 2

Page d'analyse (`/analyse`) pour **2 adultes**, sur 30 ou 90 nuits et sur la même période d'évolution (`12h`, `1j`, `4j`, `1s`, `2s`, `1m`, `Tous`). Elle regroupe cinq chiffres clés, le tableau « Nuits à regarder » (avec le prix calculé pour voir ce que l'automate va corriger), le calendrier (écart de prix, remplissage ou évolution des concurrents), le prix moyen par jour de la semaine et le comparatif « Hôtel par hôtel ».

Seuils des pistes dans « Nuits à regarder » (cette page ne change aucun prix) :

- **Monter ?** : remplissage en avance d'au moins 5 points et prix au moins 5 % sous les concurrents ; ou au moins la moitié des concurrents relevés sans offre (2 au moins), s'il reste des chambres et que mon prix n'est pas à plus de 10 % au-dessus d'eux ; ou concurrents en hausse d'au moins 10 % et mon prix monté de moins de la moitié.
- **Baisser ?** : remplissage en retard d'au moins 5 points et prix au moins 5 % au-dessus des concurrents ; ou concurrents en baisse d'au moins 10 % et mon prix baissé de moins de la moitié.

## Dashboard 3

Page `/dashboard-3` : les mêmes informations que le Dashboard, en dessin. Chaque nuit est une ligne de prix, avec un axe en euros commun à toutes les nuits : un point par hôtel, un trait fin pour la médiane des concurrents, une barre pour mon prix et un losange pour le prix calculé. Une traînée verte (hausse) ou rouge (baisse) part du prix d'avant, sur la **période d'évolution** choisie.

Cliquer sur une nuit affiche son détail à droite (en bas sur téléphone) : occupation, règle, et prix de chaque hôtel pour 1 à 4 personnes. Un prix aberrant n'est pas dessiné ; une absence d'offre s'écrit `–`.

## Récupérer les prix

Page `/recuperer` : choisir des nuits, des hôtels, un ou plusieurs nombres d'adultes et les méthodes (site de l'hôtel, Xotelo, Agoda, Trip.com), puis lancer un relevé. Une case à part relève aussi mes prix sur la page Booking de mon hôtel, sans tirage au sort (seulement pour mon hôtel). « Scripts en parallèle » est le nombre de relevés menés en même temps ; chaque script attend le délai indiqué entre deux de ses relevés. Pour chaque prix, une méthode est tirée au sort parmi celles choisies ; si elle échoue ou ne trouve rien, une autre est essayée, jamais deux fois la même. Le site de l'hôtel n'est lu que pour les hôtels qui en ont un. Un `–` n'est enregistré que si Xotelo ou le site de l'hôtel dit qu'il n'y a plus de chambre. Quand plusieurs sites ont répondu en moins de 24 heures, les pages et le calcul gardent le moins cher. Au-delà, une flèche du Dashboard peut venir d'un simple changement de site. Après 10 échecs de suite, le relevé s'arrête tout seul. Fermer la page ne l'arrête pas ; relancer l'interface si. Les prix déjà trouvés restent dans l'historique. Ceux des concurrents pour 2 adultes comptent dans le prochain calcul de mes prix.

## Stratégies de prix

Deux stratégies calculent mes prix, détaillées dans `price.md` :

- **V1** compare le remplissage de chaque nuit à un objectif fixe, puis place mon prix entre ceux des concurrents ;
- **Prévision** part des prix vendus ces 8 dernières semaines, ajustés à la saison, puis monte ou baisse selon le nombre de chambres attendues. Elle a besoin du PMS (`PMS_URL` et `PMS_API_KEY`), lu toutes les heures en lecture seule.

Dans « Paramètres », « Autres paramètres », **Stratégie appliquée** choisit celle dont les prix partent vers WuBook (V1 par défaut). **Stratégies affichées** choisit celles que la page `/strategies` compare au prix envoyé, sans rien envoyer. Si Prévision est appliquée et n'a pas de prix pour une nuit, le prix en place dans WuBook est gardé.

## Paramètres

Le menu « Paramètres » de l'interface a quatre pages. L'automate en tient compte sans redémarrage.

- **Mon hôtel** : nom, ville, étoiles, chambres, notes Booking et Google, page Booking (où mes prix Booking sont lus). Le nombre de chambres sert à calculer le taux d'occupation, donc mes prix. Les chambres hors vente lues dans le PMS sont retirées de ce nombre.
- **Liste des hôtels** : ajouter, modifier ou retirer un hôtel (nom, ville, TripAdvisor…). Les prix d'un concurrent comptent dans le calcul des miens ; ceux des autres, comme Esprit d'Azur, sont seulement relevés. Un hôtel retiré garde son historique. L'automate lit le site de l'hôtel s'il en a un, et Xotelo, puis garde le moins cher des deux. Un prix du site de l'hôtel est écarté s'il est inférieur à la moitié du prix le plus bas jamais relevé ailleurs pour cet hôtel (un hôtel fermé peut afficher un prix provisoire). S'il n'a toujours pas de prix, il cherche sur Agoda puis Trip.com, par le nom et la ville. Tous ces prix sont en euros, TVA comprise, sans taxe de séjour. Sur Xotelo, seuls comptent Booking, Expedia, Hotels.com, Agoda, Trip.com et les sites officiels (liste `KEPT_SITES` de `scraper/xotelo.py`).
- **Synchro WuBook** : télécharger les types de chambres depuis WuBook (en lecture seule) et choisir pour chacun le champ « Synchro adulte » (1 à 4). Ce choix sert uniquement à lire mon prix en vente dans WuBook (affiché dans le Dashboard) ; rien n'y est envoyé.
- **Autres paramètres** : nombre de nuits suivies, nuits à vendre, fréquence des relevés et du calcul, heure du relevé de ce soir, stratégie appliquée et stratégies affichées, prix minimum et maximum.

L'automate remplit la base à son premier démarrage, avec les valeurs de `src/hotelrates/database.py`. Ensuite, la base fait foi.

### Modifier la base en Python

Les champs sont décrits dans `src/hotelrates/models.py` (SQLModel). L'un d'eux n'est pas dans l'interface : `direct`, le module de `scraper/` et l'identifiant de l'hôtel sur son site. Dans le conteneur :

```
docker compose exec hotelrates python
```

```python
from hotelrates.database import Hotel, open_session

with open_session() as session:
    session.get(Hotel, "casabella").direct = "scrape_reservit:233/477513"
```

Tout est enregistré à la fin du bloc `with`, ou rien en cas d'erreur.

## Événements, jours fériés et vacances

Une ligne par édition. Les dates sont des nuits, pas des jours : on dort la veille d'un salon.

Au premier démarrage, la base reçoit les événements autour de Grasse et Cannes pour 2026 et 2027, et les vacances des zones A, B et C jusqu'à l'été 2028. `confirme` à faux signale des dates estimées, à corriger quand les vraies sont publiées. Ces deux listes ne se mettent pas à jour toutes seules.

Les jours fériés sont ajoutés tout seuls, de l'an dernier à dans deux ans, avec le week-end et le pont.

La page **Événements** permet de voir les nuits à venir ou passées, de corriger les dates, d'ajouter et de supprimer des lignes. **Préparer l'édition suivante** propose des dates décalées de 52 semaines, à confirmer.

Cette liste ne change aucun prix. Les autres pages affichent la note de la nuit, puis les noms des événements et jours fériés qui la couvrent (pas les vacances). Un nom déjà présent dans la note n'est pas répété.

## API

L'interface expose une API HTTP sous `/api` (par défaut `http://127.0.0.1:8080/api`), documentée sur `/api/docs` (accessible aussi depuis le menu « Exporter » de la page Historique).

Pour l'appeler depuis un script sans session web, créer un jeton et l'ajouter à `.env` :

```
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

```ini
API_TOKEN = "le jeton généré"
```

Passer ensuite l'en-tête `Authorization: Bearer <API_TOKEN>` (le jeton n'ouvre pas les pages web). Sans `API_TOKEN`, l'API reste accessible seulement avec la session du mot de passe de l'interface.

| Route | Rôle |
|---|---|
| `GET /api/prix` | Relevés de prix bruts, tels qu'enregistrés (`nuit_min`, `nuit_max`, `hotel`, `adulte`, `source`, `releve_min`, `offre`, `limite`, `decalage`) |
| `GET /api/prix/derniers` | Dernier relevé brut par nuit, hôtel et nombre d'adultes (`nuit_min` vaut aujourd'hui par défaut ; mêmes filtres sauf `releve_min`, `limite`, `decalage`) |
| `POST /api/prix` | Ajoute de 1 à 1 000 relevés (`prix` à `null` indique une absence d'offre, hôtel complet ou fermé ; les sources `wubook` et `wubook-lu` sont réservées à l'automate). Le prix d'un concurrent pour 2 adultes compte dans le calcul de mes prix |
| `GET /api/hotels` | Liste des hôtels configurés |
| `GET /api/chambres` | Types de chambres WuBook du dernier téléchargement (sans appeler WuBook) |

Exemples :

```bash
# Lire les derniers prix pour 2 adultes
curl -H "Authorization: Bearer $API_TOKEN" "http://127.0.0.1:8080/api/prix/derniers?adulte=2"

# Ajouter un relevé (prix: null pour un hôtel complet ou fermé)
curl -X POST -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  -d '[{"nuit": "2027-05-12", "hotel": "LaPoste", "prix": 89, "source": "manuel", "adulte": 2}]' \
  "http://127.0.0.1:8080/api/prix"
```

## Règle d'une nuit

L'interface enregistre la règle dans la base :

| `maj` | Effet |
|---|---|
| vide | suit les concurrents, selon le remplissage |
| `10` ou `-15` | comme ci-dessus, 10 % plus cher ou 15 % moins cher |
| `[250, 500]` | mon échelle de prix : 250 € si le remplissage est très en retard, 500 € s'il est en avance, entre les deux sinon |
| `[95]` | prix fixe |
| `non` | garde le prix actuel, rien n'est envoyé |

### Prix manquants des concurrents

Le calcul d'une nuit part du dernier relevé de chaque concurrent. Si d'autres sites ont répondu dans les 24 heures qui le précèdent, le moins cher compte. S'ils sont tous sans offre, le dernier prix connu ne compte que s'il a moins de 14 jours. Un prix aberrant est écarté. Une suite d'au plus 3 nuits sans prix reprend le prix de la nuit voisine ; une suite plus longue reste vide. Une nuit qui a moins de 3 prix (ou moins que le nombre de concurrents s'il y en a moins de 3) n'est pas calculée : le prix en place reste.

## Fichiers de configuration

| Fichier | Contenu |
|---|---|
| `.env` | identifiants et options ci-dessous |

| Option de `.env` | Effet | Par défaut |
|---|---|---|
| `WUBOOK_TOKEN` | jeton permanent, à créer sur https://wubook.net/wauth/wauth/dash/wired/ (sert aussi à la page « Synchro WuBook ») | |
| `WUBOOK_LCODE` | numéro de l'hôtel dans WuBook (sert aussi à la page « Synchro WuBook ») | |
| `UI_PASSWORD` | mot de passe de l'interface, fermée sans lui | |
| `API_TOKEN` | jeton de l'API (`Authorization: Bearer …`), qui sans lui ne s'ouvre qu'avec le mot de passe de l'interface | |
| `UI_HOST`, `UI_PORT` | adresse et port de l'interface | `127.0.0.1`, `8080` |
| `MIN_PRICE`, `MAX_PRICE` | prix minimum et maximum d'une base neuve ; ensuite, ils se changent dans « Autres paramètres » | `45`, `600` |
| `PMS_URL` | adresse de l'API du PMS en lecture seule (ex. `https://…/api/v1`), active avec `PMS_API_KEY` la stratégie Prévision et la lecture des chambres hors vente | |
| `PMS_API_KEY` | clé d'accès à l'API du PMS (`Authorization: Bearer …`), jamais affichée dans les journaux | |
| `MAX_JOB_SECONDS` | durée au-delà de laquelle une tâche bloquée fait redémarrer l'automate | `3600` |

## Développement

Python 3.12 ou plus récent.

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

Les tests utilisent un faux WuBook et une base temporaire.

**`run.py` et `run_ui.py` utilisent les vrais identifiants.** Avec le fichier `.env` de l'hôtel, `run.py` envoie des prix à WuBook ; l'interface enregistre les règles et les demandes de mise à jour dans la base. Un paramètre changé dans l'interface agit sur l'automate qui partage le même dossier `data/`.
