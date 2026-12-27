# HotelRates

HotelRates relève les prix des hôtels concurrents, calcule le prix de chaque nuit selon le remplissage, et l'envoie à WuBook.

- **L'automate** (`run.py`) travaille seul : relevés, calcul et envoi, toutes les 10 minutes par défaut.
- **L'interface** (`run_ui.py`) montre les prix, leur historique et l'état de l'automate. Elle sert aussi à choisir la règle d'une nuit, les hôtels suivis et les réglages de l'automate.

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
| Nuits, règles, événements, dernier prix de chaque concurrent | Google Sheet, modifiable à la main |
| Tous les prix relevés, les miens compris, pour 1 à 4 adultes (`prix` vide = aucune offre au relevé, hôtel complet ou fermé) | table `prixhotel` de `data/hotelrates.db` (SQLite) |
| Chambres libres, règle et événement de mes nuits | table `etatnuit` de la même base |
| Hôtels : le mien, les concurrents, ceux seulement suivis | table `hotel` de la même base |
| Réglages de l'automate | table `reglages` de la même base |
| Types de chambres WuBook et leur choix « Synchro adulte » | table `typechambre` de la même base |
| Événements (salons, festivals…), jours fériés et vacances scolaires | table `evenement` de la même base |
| Journal de l'automate | `data/automate.log` |

**Sauvegarder `data/`** : une nuit passée disparaît du Sheet, l'historique est sa seule trace. La page Historique permet aussi de télécharger la base ou un fichier CSV (bouton « Exporter »).

À chaque démarrage, l'automate copie dans l'historique les prix du Sheet qui n'y sont pas encore.

### Mise à jour depuis une version précédente

Si `data/hotelrates.db` contient encore les anciennes tables (`prix_concurrents`, `prix_par_adultes`, `mes_prix`), elles sont fusionnées automatiquement au premier démarrage dans `prixhotel` et `etatnuit`, après une copie de sauvegarde `data/hotelrates-avant-fusion-AAAA-MM-JJ-HHMMSS.db`.

Les prix relevés sur Xotelo jusqu'au 27/12/2026 étaient hors taxes. Au premier démarrage, la TVA (10 %) est ajoutée une seule fois à ces prix et à ceux repris du Sheet, après une copie de sauvegarde `data/hotelrates-avant-tva-<date>.db`.

Une fois tout vérifié, cette copie peut être supprimée. Pour revenir en arrière, arrêter les conteneurs et remettre la copie à la place de `data/hotelrates.db`.

### Compléter l'historique avec une ancienne copie du Sheet

Une copie de Feuille1 gardée dans un autre onglet peut servir de point de comparaison. L'ajouter à `clients.yml`, avec le jour où elle a été faite :

```yaml
    copies:
        Test_Feuille: 2026-05-16
```

L'automate la reprend à son prochain démarrage, une seule fois : l'onglet peut ensuite être supprimé.

## Dashboard

Page d'accueil de l'interface (`/`), avec quatre onglets pour **1, 2, 3 et 4 personnes** :

- **Date** : date de la nuit et événement éventuel du Google Sheet.
- **Occupation** : taux d'occupation et chambres libres (du Sheet).
- **Prix actuel** : mon prix lu dans WuBook, dans le type de chambre choisi page « Synchro WuBook » (si plusieurs types ont le même nombre d'adultes, le moins cher est retenu ; `–` si aucun type n'est choisi).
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

## Paramètres

Le menu « Paramètres » de l'interface a quatre pages. L'automate en tient compte sans redémarrage.

- **Mon hôtel** : nom, ville, étoiles, chambres, notes Booking et Google. Pour information : ces champs ne changent pas mes prix.
- **Liste des hôtels** : ajouter, modifier ou retirer un hôtel (nom, ville, TripAdvisor…). Les prix d'un concurrent comptent dans le calcul des miens ; ceux des autres, comme Esprit d'Azur, sont seulement relevés. Un hôtel ajouté reçoit sa colonne dans le Sheet au relevé suivant. Un hôtel retiré garde son historique et sa colonne. Les prix sont d'abord relevés sur Xotelo, puis sur Agoda et Trip.com, où l'hôtel est cherché par son nom et sa ville. Sur Xotelo, seuls comptent Booking, Expedia, Hotels.com, Agoda, Trip.com et les sites officiels (liste `KEPT_SITES` de `scraper/xotelo.py`). Xotelo donne des prix hors taxes : l'automate y ajoute la TVA (10 %), sans la taxe de séjour.
- **Synchro WuBook** : télécharger les types de chambres depuis WuBook (en lecture seule) et choisir pour chacun le champ « Synchro adulte » (1 à 4). Ce choix sert uniquement à lire mon prix en vente dans WuBook (affiché dans le Dashboard) ; rien n'y est envoyé.
- **Autres paramètres** : nombre de nuits suivies, fréquence des relevés et du calcul, heure du relevé de ce soir, prix minimum et maximum.

L'automate remplit la base à son premier démarrage, avec les valeurs de `src/hotelrates/database.py`. Ensuite, la base fait foi : `hotels.yml` n'existe plus et l'onglet `configHotelsConcurrents` du Sheet n'est plus lu.

### Modifier la base en Python

Les champs sont décrits dans `src/hotelrates/models.py` (SQLModel). L'un d'eux n'est pas dans l'interface : `direct`, le module de `scraper/` qui lit le site d'un hôtel. Dans le conteneur :

```
docker compose exec hotelrates python
```

```python
from hotelrates.database import Hotel, open_session

with open_session() as session:
    session.get(Hotel, "casabella").direct = "scrape_casabella"
```

Tout est enregistré à la fin du bloc `with`, ou rien en cas d'erreur.

## Événements, jours fériés et vacances

Une ligne par édition. Les dates sont des nuits, pas des jours : on dort la veille d'un salon.

Au premier démarrage, la base reçoit les événements autour de Grasse et Cannes pour 2026 et 2027, et les vacances des zones A, B et C jusqu'à l'été 2028. `confirme` à faux signale des dates estimées, à corriger quand les vraies sont publiées. Ces deux listes ne se mettent pas à jour toutes seules.

Les jours fériés sont ajoutés tout seuls, de l'an dernier à dans deux ans, avec le week-end et le pont.

La page **Événements** permet de voir les nuits à venir ou passées, de corriger les dates, d'ajouter et de supprimer des lignes. **Préparer l'édition suivante** propose des dates décalées de 52 semaines, à confirmer.

Cette liste ne change aucun prix. Les autres pages affichent toujours la colonne `Evenement` du Sheet.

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
| `GET /api/prix` | Relevés de prix (`nuit_min`, `nuit_max`, `hotel`, `adulte`, `source`, `releve_min`, `offre`, `limite`, `decalage`) |
| `GET /api/prix/derniers` | Dernier relevé connu par nuit, hôtel et nombre d'adultes (`nuit_min` vaut aujourd'hui par défaut ; mêmes filtres sauf `releve_min`, `limite`, `decalage`) |
| `POST /api/prix` | Ajoute de 1 à 1 000 relevés (`prix` à `null` indique une absence d'offre, hôtel complet ou fermé ; les sources `wubook` et `wubook-lu` sont réservées à l'automate) |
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

Un prix ajouté par l'API, ou corrigé à la main dans le Sheet, n'a pas le même effet : le premier est affiché dans les pages mais n'entre pas dans le calcul de mes prix (qui lit toujours le Sheet), le second entre dans le calcul mais n'est pas affiché tant qu'un relevé existe dans la base.

## Règle d'une nuit

L'interface remplit la colonne `maj` du Sheet. On peut aussi l'écrire à la main :

| `maj` | Effet |
|---|---|
| vide | suit les concurrents, selon le remplissage |
| `10` ou `-15` | comme ci-dessus, 10 % plus cher ou 15 % moins cher |
| `[250, 500]` | mon échelle de prix : 250 € si le remplissage est très en retard, 500 € s'il est en avance, entre les deux sinon |
| `[95]` | prix fixe |
| `non` | garde le prix actuel |

## Fichiers de configuration

| Fichier | Contenu |
|---|---|
| `clients.yml` | hôtels gérés et leur Sheet. `copies` : anciennes copies du Sheet à reprendre dans l'historique |
| `.env` | identifiants et options ci-dessous |

| Option de `.env` | Effet | Par défaut |
|---|---|---|
| `WUBOOK_TOKEN` | jeton permanent, à créer sur https://wubook.net/wauth/wauth/dash/wired/ (sert aussi à la page « Synchro WuBook ») | |
| `WUBOOK_LCODE` | numéro de l'hôtel dans WuBook (sert aussi à la page « Synchro WuBook ») | |
| `UI_PASSWORD` | mot de passe de l'interface, fermée sans lui | |
| `API_TOKEN` | jeton de l'API (`Authorization: Bearer …`), qui sans lui ne s'ouvre qu'avec le mot de passe de l'interface | |
| `UI_HOST`, `UI_PORT` | adresse et port de l'interface | `127.0.0.1`, `8080` |
| `MIN_PRICE`, `MAX_PRICE` | prix minimum et maximum d'une base neuve ; ensuite, ils se changent dans « Autres paramètres » | `45`, `600` |
| `MAX_JOB_SECONDS` | durée au-delà de laquelle une tâche bloquée fait redémarrer l'automate | `3600` |

## Développement

Python 3.12 ou plus récent.

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

Les tests utilisent un faux Sheet et un faux WuBook.

**`run.py` et `run_ui.py` utilisent les vrais.** Avec le fichier `.env` de l'hôtel, `run.py` modifie le Google Sheet et envoie des prix à WuBook ; l'interface modifie le Sheet quand on enregistre une règle ou qu'on demande une mise à jour. Un paramètre changé dans l'interface agit sur l'automate qui partage le même dossier `data/`.
