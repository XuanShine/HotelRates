# Comment le prix d'une nuit est calculé

Ce document décrit les algorithmes de prix de HotelRates : celui en service, celui à l'essai, et ceux gardés pour plus tard. Il explique aussi pourquoi chacun a été choisi ou écarté.

| Algorithme | Idée | État |
|---|---|---|
| **V1** | Un objectif de remplissage identique toute l'année, puis une place dans les prix des concurrents | En service : c'est lui qui envoie les prix |
| **A. Paliers** | En retard sur l'an passé : le moins cher des concurrents. Sinon : le prix de l'an passé, augmenté de l'avance | Écarté |
| **B. Glissant** | Comme A, mais le prix bouge peu à peu, chambre par chambre | **À l'essai** (V2) : calculé, jamais envoyé |
| **C. Marché corrigé** | B, avec un prix de l'an passé corrigé par l'évolution des concurrents | Possible à partir de décembre 2027 |

Les montants des exemples sont inventés. Le dépôt est public : aucun vrai chiffre de l'hôtel n'est écrit ici.

## Les mots utilisés

- **J-14** : 14 jours avant l'arrivée.
- **Réservé** : chambres déjà réservées pour la nuit, au moment du calcul.
- **Réservé l'an passé** : chambres réservées l'an dernier pour la même période, **au même J-x**. Pas le remplissage final.
- **Écart** : réservé moins réservé l'an passé, en chambres. Négatif : on est en retard.
- **Prix de l'an passé** : prix auquel les chambres se vendaient l'an dernier vers le même J-x.
- **Moins cher, médian, plus cher** : les prix des concurrents pour la nuit. Le médian est celui du milieu : la moitié des concurrents sont en dessous.

## V1 : l'objectif fixe (en service)

Code : `src/hotelrates/price.py`, fonctions `evaluer_performance_booking` et `calcul_prix`.

**1. L'objectif de remplissage** ne dépend que du nombre de jours restants. Entre deux points, il est calculé en ligne droite.

| J-90 | J-60 | J-30 | J-14 | J-7 | J-3 | J-0 |
|---|---|---|---|---|---|---|
| 10 % | 20 % | 40 % | 60 % | 75 % | 85 % | 95 % |

**2. L'écart** = remplissage du jour − objectif, en points. Les chambres hors vente, lues dans le PMS, sont retirées du total ; les options de groupe comptent comme occupées ; sans accès au PMS, l'ancien total fixe sert.

**3. Le prix** est une place dans les prix des concurrents, rangés du moins cher au plus cher :

- écart de −25 points ou moins : le prix du moins cher ;
- écart de +15 points ou plus : le prix du plus cher ;
- entre les deux : une place intermédiaire.

**Exemple.** À J-14, 15 chambres sur 36 sont réservées, soit 42 %. L'objectif est de 60 %, l'écart de −18 points. Avec des concurrents à 45, 70 et 110 €, le prix est d'environ 53 €.

**Points forts.** Simple, et suit le marché : si tous les concurrents montent, le prix monte.

**Défauts.**

- L'objectif est le même en août et en janvier, un samedi et un dimanche.
- Il est trop haut : presque toutes les nuits sont jugées « en retard », même celles qui finissent pleines. Le prix reste alors collé au moins cher.
- Il ne sait pas à quel prix l'hôtel se vendait l'an dernier.

## Ce que A, B et C ont en commun

Ils comparent la nuit à l'an passé, au lieu d'un objectif fixe.

**Nuits comparables.** On recule de 364 jours (52 semaines), pour tomber sur le même jour de la semaine. On prend ensuite toutes les nuits de 14 jours avant à 14 jours après, et on fait la moyenne. Une nuit exceptionnelle ou un groupe pèse ainsi beaucoup moins. Un dimanche n'est comparé qu'à des dimanches, car il se remplit moins.

**Réservé l'an passé.** Pour chaque nuit comparable, on compte les chambres réservées au même nombre de jours de l'arrivée et à la même heure. Une réservation annulée plus tard compte jusqu'à son annulation : à ce moment-là, elle était bien dans le planning.

**En chambres, pas en %.** Le nombre de chambres en vente change d'une année à l'autre. Avec moins de chambres à vendre, le même nombre de clients donne un % plus haut, sans que la demande ait changé.

**Prix de l'an passé.** C'est le prix médian par nuit des ventes faites vers le même J-x (entre la moitié du délai et 1,6 fois le délai, plus 2 jours). On garde seulement :

- les doubles classiques (`2C`), car c'est le prix que HotelRates envoie ;
- les séjours de 7 nuits au plus et les réservations de 4 chambres au plus : les longs séjours et les groupes ont des tarifs négociés, bien plus bas ;
- les réservations non annulées, à 20 € par nuit au moins.

S'il y a moins de 15 ventes, on élargit à 21 puis à 28 jours autour, puis à tous les délais.

## A. Paliers (écarté)

- Écart négatif : prix du concurrent le moins cher.
- Sinon : le plus haut entre le prix de l'an passé et le moins cher, multiplié par (1 + écart ÷ chambres en vente).

**Exemple.** L'an passé : 5 chambres réservées sur 36, à 50 €. Le moins cher est à 45 €.

- 4 réservées : 45 €.
- 5 réservées : 50 €.
- 10 réservées : 50 × (1 + 5 ÷ 36) = 57 €.

**Pourquoi écarté.**

- **Il saute.** Avec 80 € l'an passé et un moins cher à 45 €, une seule chambre de retard fait tomber le prix de 80 à 45 €. Une annulation suffit.
- **Il brade un hôtel presque plein.** À J-1, avec 31 chambres réservées contre 33 l'an passé, il passe au prix le moins cher alors qu'il ne reste que 5 chambres.
- **Il monte trop peu pendant un événement.** Il ne regarde pas les autres concurrents.

## B. Glissant (la V2 à l'essai)

Code : `src/hotelrates/price_v2.py`, fonction `sliding_price`. Les séjours viennent du PMS (`src/hotelrates/pms.py`).

### Le calcul

**1. Prix de départ** = le plus haut entre le prix de l'an passé et le concurrent le moins cher.

**2. En retard** (écart négatif) : −5 % du prix de départ par chambre de retard, **sans jamais passer sous le concurrent le moins cher**. Le prix de départ ne baisse pas :

- avant J-30, car il est trop tôt pour conclure ;
- si 85 % des chambres en vente sont déjà réservées : les dernières se vendront.

**3. En avance** (écart positif) : le prix monte peu à peu.

- À +10 chambres : le prix médian des concurrents, ou le départ + 20 % si c'est plus haut.
- À +20 chambres : le prix du plus cher, ou le départ + 40 % si c'est plus haut.
- Au-delà : il ne monte plus.

**4. La règle de la nuit** (colonne `maj`) s'applique ensuite.

- Un nombre, comme `10` ou `-15`, ajoute ou retire ce pourcentage.
- Une échelle, un prix fixe ou `non` restent prioritaires : la V2 ne donne alors aucun prix.

**5. Les bornes** : le résultat reste entre le prix minimum et le prix maximum des paramètres.

### Exemples

Hôtel de 36 chambres en vente, à J-14. L'an passé : 5 chambres réservées, à 50 €. Concurrents : 45 € (moins cher), 70 € (médian), 110 € (plus cher).

| Réservé | Écart | V1 | A | **B** | Calcul de B |
|---|---|---|---|---|---|
| 2 | −3 | 45 € | 45 € | **45 €** | 50 − 15 % = 42,50 €, arrêté à 45 € |
| 3 | −2 | 45 € | 45 € | **45 €** | 50 − 10 % |
| 4 | −1 | 45 € | 45 € | **47,50 €** | 50 − 5 % |
| 5 | 0 | 45 € | 50 € | **50 €** | prix de départ |
| 8 | +3 | 45 € | 54 € | **56 €** | 3/10 du chemin entre 50 et 70 € |
| 10 | +5 | 45 € | 57 € | **60 €** | la moitié du chemin entre 50 et 70 € |
| 15 | +10 | 53 € | 64 € | **70 €** | prix médian |
| 25 | +20 | 99 € | 78 € | **110 €** | prix du plus cher |

D'autres situations :

| Situation | V1 | A | **B** |
|---|---|---|---|
| 2 chambres de retard, 80 € l'an passé | 45 € | 45 € | **72 €** |
| 2 chambres de retard, moins cher à 60 €, 50 € l'an passé | 60 € | 60 € | **60 €** |
| Événement : concurrents à 90, 180 et 400 €, 80 € l'an passé, +10 chambres | 120 € | 115 € | **180 €** |
| J-1, 31 réservées contre 33 l'an passé, 70 € l'an passé | 69 € | 45 € | **70 €** |
| J-60, aucune réservée contre 3 l'an passé, 50 € l'an passé | 51 € | 45 € | **50 €** |

### Les réglages

Ce sont les constantes en haut de `price_v2.py`.

| Constante | Valeur | Si on l'augmente |
|---|---|---|
| `DROP_PER_ROOM` | 5 % | le prix rejoint plus vite le moins cher en cas de retard |
| `NO_DROP_BEFORE` | 30 jours | le prix peut baisser plus tôt |
| `NEARLY_FULL` | 85 % | un hôtel presque plein peut encore baisser |
| `ROOMS_TO_MEDIAN`, `ROOMS_TO_TOP` | 10, 20 chambres | le prix monte plus lentement en cas d'avance |
| `MIN_RISE_MEDIAN`, `MIN_RISE_TOP` | 1,2 et 1,4 | le prix monte plus haut quand le marché est bon marché |
| `WINDOW` | 14 jours | la comparaison est plus stable, mais mélange davantage les saisons |

Les 5 % par chambre ont été choisis le 29/12/2026. À 10 %, le prix rejoindrait le moins cher deux fois plus vite, donc plus près de A.

### Sans prix V2

La V2 ne devine rien. Elle ne donne aucun prix, et la page en dit la raison, s'il manque :

- assez de prix concurrents (même règle que la V1 : 3 au moins) ;
- le remplissage ou un prix comparable de l'an passé ;
- le nombre de chambres en vente.

## C. Marché corrigé (pour plus tard)

Le prix de l'an passé vieillit : si tous les concurrents ont monté de 10 % en un an, repartir de l'ancien prix est trop bas.

- Prix de l'an passé corrigé = prix de l'an passé × (médian des concurrents aujourd'hui ÷ médian des concurrents l'an passé, au même J-x).
- Le reste est identique à B.

**Exemple.** 50 € l'an passé, un médian passé de 65 à 70 € : 50 × 70 ÷ 65 = 54 €.

**Pourquoi pas maintenant.** Il faut les prix des concurrents de l'an dernier. HotelRates les relève en continu depuis le 26/12/2026 : le calcul sera possible à partir de fin décembre 2027.

## Autres pistes

- **Fêtes et événements : à régler avant de mettre la V2 en service.** 364 jours plus tôt, Pâques, un pont ou un salon ne tombent pas à la même date. On pourrait comparer un salon au même salon, avec la table `evenement`. Non décidé.
- **Prudence loin de l'arrivée.** Avant J-14, les réservations déjà reçues prévoient mal le remplissage final. On pourrait réduire l'effet de l'écart quand la nuit est loin.
- **Vitesse des réservations.** Regarder les chambres vendues ces 3 derniers jours, pour réagir plus vite à une demande soudaine.
- **Plusieurs années.** Avec deux ou trois ans d'historique, faire la moyenne des années au lieu d'une seule.
- **Durée minimale de séjour.** Demander 2 nuits quand l'avance est forte, au lieu de seulement monter le prix.

## L'essai de la V2

La tâche `try_price_v2` de l'automate passe toutes les heures :

1. elle lit les séjours dans le PMS, en lecture seule et sans aucun nom de client ;
2. elle calcule le prix V2 de chaque nuit ;
3. elle l'enregistre dans la table `essaiv2`, à côté du dernier prix V1 envoyé.

Pour la lancer sans attendre : `python -m hotelrates.price_v2`.

**Rien n'est envoyé à WuBook.** La page « Essai V2 » montre les deux prix et la raison de chacun. Une ligne est gardée par nuit et par jour.

### Comment juger l'essai

Après 3 à 4 semaines, regarder les nuits passées :

1. **Les nuits où la V2 était plus chère.** Se sont-elles bien remplies quand même ? Si oui, la V1 vendait trop bas.
2. **Les nuits où la V2 était moins chère.** Sont-elles restées vides ? Si oui, la V1 vendait trop haut.
3. **Les sauts de prix.** La V2 doit bouger peu à peu d'un jour à l'autre.
4. **Les prix surprenants.** Lire la raison, et vérifier le prix de l'an passé et les concurrents de la nuit.

**Limite :** l'essai ne dit pas combien de clients auraient accepté le prix V2, puisqu'ils ont vu le prix V1. Seule une mise en service progressive le montrera, par exemple avec un écart limité à 15 % autour de la V1.

## Limites connues de la V2

- Elle ne connaît qu'une seule année. Si l'an dernier était mauvais ou inhabituel, elle le prend quand même pour repère.
- **Elle est trop basse pendant les événements.** Constat du premier essai, le 29/12/2026 : pour les nuits de salon encore lointaines, la V2 est bien moins chère que la V1. Trois causes :
  - le salon ne tombe pas à la même date que l'an passé, et la moyenne sur 4 semaines efface son prix ;
  - sans avance, le prix part de l'an passé ou du moins cher, même si le reste du marché a déjà monté ;
  - une règle comme `50` s'ajoute alors à un prix de départ trop bas.

  D'ici là, garder une échelle ou un prix fixe pour ces nuits.
- Le concurrent le moins cher sert de plancher : un seul concurrent qui brade tire le prix vers le bas.
- Les annulations d'avant le PMS viennent d'un import unique depuis WuBook. Sans cet import, l'an passé est sous-compté et la V2 est un peu trop optimiste.
