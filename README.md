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
| Journal de l'automate | `data/automate.log` |

**Sauvegarder `data/`** : une nuit passée disparaît du Sheet, l'historique est sa seule trace. La page Historique permet aussi de télécharger la base ou un fichier CSV (bouton « Exporter »).

À chaque démarrage, l'automate copie dans l'historique les prix du Sheet qui n'y sont pas encore.

### Mise à jour depuis une version précédente

Si `data/hotelrates.db` contient encore les anciennes tables (`prix_concurrents`, `prix_par_adultes`, `mes_prix`), elles sont fusionnées automatiquement au premier démarrage dans `prixhotel` et `etatnuit`, après une copie de sauvegarde `data/hotelrates-avant-fusion-AAAA-MM-JJ-HHMMSS.db`.

Une fois tout vérifié, cette copie peut être supprimée. Pour revenir en arrière, arrêter les conteneurs et remettre la copie à la place de `data/hotelrates.db`.

### Compléter l'historique avec une ancienne copie du Sheet

Une copie de Feuille1 gardée dans un autre onglet peut servir de point de comparaison. L'ajouter à `clients.yml`, avec le jour où elle a été faite :

```yaml
    copies:
        Test_Feuille: 2026-05-16
```

L'automate la reprend à son prochain démarrage, une seule fois : l'onglet peut ensuite être supprimé.

## Prix pour 1 à 4 adultes

Le menu « Adultes » de l'interface affiche quatre pages (1, 2, 3 et 4 adultes) avec les prix publics de mon hôtel et de tous les hôtels suivis, lus sur Xotelo. Le prix affiché pour mon hôtel est son prix public : il peut différer de celui envoyé à WuBook.

L'automate relève une nuit toutes les 30 minutes par défaut (environ 2 jours pour couvrir 90 nuits). La fréquence se règle dans « Paramètres » → « Autres paramètres ».

## Paramètres

Le menu « Paramètres » de l'interface a trois pages. L'automate en tient compte sans redémarrage.

- **Mon hôtel** : nom, ville, étoiles, chambres, notes Booking et Google. Pour information : ces champs ne changent pas mes prix.
- **Liste des hôtels** : ajouter, modifier ou retirer un hôtel (nom, ville, TripAdvisor…). Les prix d'un concurrent comptent dans le calcul des miens ; ceux des autres, comme Esprit d'Azur, sont seulement relevés. Un hôtel ajouté reçoit sa colonne dans le Sheet au relevé suivant. Un hôtel retiré garde son historique et sa colonne. Les prix sont d'abord relevés sur Xotelo, puis sur Agoda et Trip.com, où l'hôtel est cherché par son nom et sa ville.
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
| `POST /api/prix` | Ajoute de 1 à 1 000 relevés (`prix` à `null` indique une absence d'offre, hôtel complet ou fermé ; la source `wubook` est réservée à l'automate) |
| `GET /api/hotels` | Liste des hôtels configurés |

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
| `WUBOOK_TOKEN` | jeton permanent, à créer sur https://wubook.net/wauth/wauth/dash/wired/ | |
| `WUBOOK_LCODE` | numéro de l'hôtel dans WuBook | |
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
