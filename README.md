# HotelRates

HotelRates relève les prix des hôtels concurrents, calcule le prix de chaque nuit selon le remplissage, et l'envoie à WuBook.

- **L'automate** (`run.py`) travaille seul : relevés, calcul et envoi, toutes les 10 minutes.
- **L'interface** (`run_ui.py`) montre les prix, leur historique et l'état de l'automate. Elle sert aussi à choisir la règle d'une nuit.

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
| Tous les prix relevés et tous mes prix, pour comparer les années | `data/hotelrates.db` (SQLite) |
| Journal de l'automate | `data/automate.log` |

**Sauvegarder `data/`** : une nuit passée disparaît du Sheet, l'historique est sa seule trace. La page Historique permet aussi de télécharger la base ou un fichier CSV (bouton « Exporter »).

À chaque démarrage, l'automate copie dans l'historique les prix du Sheet qui n'y sont pas encore.

### Compléter l'historique avec une ancienne copie du Sheet

Une copie de Feuille1 gardée dans un autre onglet peut servir de point de comparaison. L'ajouter à `clients.yml`, avec le jour où elle a été faite :

```yaml
    copies:
        Test_Feuille: 2026-05-16
```

L'automate la reprend à son prochain démarrage, une seule fois : l'onglet peut ensuite être supprimé.

## Règle d'une nuit

L'interface remplit la colonne `maj` du Sheet. On peut aussi l'écrire à la main :

| `maj` | Effet |
|---|---|
| vide | suit les concurrents, selon le remplissage |
| `10` ou `-15` | comme ci-dessus, 10 % plus cher ou 15 % moins cher |
| `[250, 500]` | mon échelle de prix : 250 € si le remplissage est très en retard, 500 € s'il est en avance, entre les deux sinon |
| `[95]` | prix fixe |
| `non` | garde le prix actuel |

## Réglages

| Fichier | Contenu |
|---|---|
| `clients.yml` | hôtels gérés. `days` : nombre de jours à venir dont les prix sont relevés en continu. `copies` : anciennes copies du Sheet à reprendre dans l'historique |
| `hotels.yml` | concurrents pris en compte dans le calcul |
| `.env` | identifiants et options ci-dessous |

| Option de `.env` | Effet | Par défaut |
|---|---|---|
| `WUBOOK_TOKEN` | jeton permanent, à créer sur https://wubook.net/wauth/wauth/dash/wired/ | |
| `WUBOOK_LCODE` | numéro de l'hôtel dans WuBook | |
| `UI_PASSWORD` | mot de passe de l'interface, fermée sans lui | |
| `UI_HOST`, `UI_PORT` | adresse et port de l'interface | `127.0.0.1`, `8080` |
| `MIN_PRICE`, `MAX_PRICE` | bornes des prix envoyés à WuBook, en euros | `45`, `600` |
| `MAX_JOB_SECONDS` | durée au-delà de laquelle une tâche bloquée fait redémarrer l'automate | `3600` |

## Développement

Python 3.12 ou plus récent.

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover tests
```

Les tests utilisent un faux Sheet et un faux WuBook.

**`run.py` et `run_ui.py` utilisent les vrais.** Avec le fichier `.env` de l'hôtel, `run.py` modifie le Google Sheet et envoie des prix à WuBook ; l'interface modifie le Sheet quand on enregistre une règle ou qu'on demande une mise à jour.
