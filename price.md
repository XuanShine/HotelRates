# Comment le prix d'une nuit est calculé

Ce document décrit les algorithmes de prix de HotelRates : les deux stratégies en service, V1 et Prévision, et ceux écartés ou gardés pour plus tard. Il explique aussi pourquoi.

**La stratégie appliquée se choisit dans Paramètres, Autres paramètres.** Ses prix partent vers WuBook. La page « Stratégies » compare les stratégies affichées, sans rien envoyer.

| Algorithme | Idée | État |
|---|---|---|
| **V1** | Un objectif de remplissage identique toute l'année, puis une place dans les prix des concurrents | **En service**, appliquée par défaut |
| **Prévision** | Les prix vendus ces 8 dernières semaines, ajustés à la saison, puis au nombre de chambres attendues | **En service**, à choisir dans les paramètres |
| **A. Paliers** | En retard sur l'an passé : le moins cher des concurrents. Sinon : le prix de l'an passé, augmenté de l'avance | Écarté |
| **B. Glissant** | Comme A, mais le prix bouge peu à peu, chambre par chambre | Essayé (V2), puis remplacé par Prévision |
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

## Prévision : les ventes récentes et les chambres attendues (en service)

Code : `src/hotelrates/prevision.py`. Les séjours viennent du PMS (`src/hotelrates/pms.py`), lus toutes les heures, sans aucun nom de client.

### Le calcul

**1. La part habituelle.** Pour chaque vente des 8 dernières semaines, on divise le prix payé par celui des concurrents : 60 € quand leur prix médian est de 80 €, cela fait 75 %. On garde la part médiane des ventes faites vers le même J-x (entre la moitié du délai et 1,6 fois le délai, plus 2 jours), le dimanche à part. Elle ne dépasse jamais 100 %.

**2. Le prix de départ** = la moyenne de deux repères :

- la part habituelle × le niveau des concurrents **autour de la nuit** (7 nuits avant, 7 nuits après) : c'est la saison ;
- la part habituelle × le prix médian des concurrents **cette nuit-là** : c'est l'événement ou le week-end.

**3. Les chambres attendues** = les chambres déjà prises + celles qui arrivent d'habitude entre ce J-x et l'arrivée. Ce nombre est la moyenne de deux mesures : les 8 dernières semaines, et l'an passé à la même période (±14 jours). Le dimanche est compté à part.

**4. L'ajustement** : +2 % par chambre attendue au-dessus de 72 % de remplissage, −2 % par chambre en dessous.

**5. Les limites** : jamais sous le concurrent le moins cher de la nuit, puis entre le prix minimum et le prix maximum des paramètres.

**6. La règle de la nuit** (colonne `maj`) s'applique comme pour la V1 : un nombre ajoute ou retire ce pourcentage, une échelle ou un prix fixe remplacent le calcul, `non` garde le prix en place.

### Exemple

Hôtel de 30 chambres en vente, à J-14.

| Étape | Calcul | Résultat |
|---|---|---|
| Part habituelle | ventes récentes à 75 % du prix des concurrents | 75 % |
| Repère de saison | 75 % × 80 € | 60 € |
| Repère de la nuit | 75 % × 96 € (petit événement) | 72 € |
| Prix de départ | moyenne de 60 et 72 € | 66 € |
| Chambres attendues | 12 prises + 13 à venir | 25 |
| Remplissage normal | 72 % de 30 | 21,6 |
| Ajustement | 3,4 chambres de plus × 2 % | +6,8 % |
| **Prix** | 66 € × 1,068 | **70,49 €** |

### Les réglages

Ce sont les constantes en haut de `prevision.py`.

| Constante | Valeur | Si on l'augmente |
|---|---|---|
| `WEEKS` | 8 semaines | le repère est plus stable, mais réagit moins vite |
| `MIN_SALES` | 8 ventes | le calcul prend plus souvent des ventes à d'autres délais |
| `PRICE_PER_ROOM` | 2 % | le prix bouge plus fort avec le remplissage attendu |
| `NORMAL_OCCUPANCY` | 72 % | le prix baisse partout |
| `HIGHEST_SHARE` | 100 % | le prix de départ peut dépasser celui des concurrents |
| `OLDEST_READING` | 60 jours | des prix de concurrents plus anciens comptent pour les nuits passées |

### Quand elle ne donne pas de prix

La raison est écrite sur la page « Stratégies ». Il manque :

- assez de prix concurrents (même règle que la V1 : 3 au moins) ;
- 8 ventes dans les 8 dernières semaines ;
- les chambres libres, ou les séjours du PMS.

**Si Prévision est appliquée, la nuit garde alors son prix en place dans WuBook.** Elle ne repasse pas toute seule à la V1 : le prix sauterait d'une stratégie à l'autre.

Si le PMS ne répond pas, le calcul continue avec les derniers séjours lus. Les chambres libres viennent toujours de WuBook.

### Pourquoi elle

Rejouée sur 514 nuits passées, chaque réservation à sa vraie date, elle fait mieux que la V1 et que la V2 « Glissant ». Elle ne bat pas les prix réels de l'époque, et ce test ne dit pas comment les clients réagiraient vraiment à d'autres prix.

Une première version prenait le prix des 8 dernières semaines tel quel, moyenné avec 80 % du médian des concurrents. Elle avait une saison de retard : trop chère en octobre, trop basse en mai. D'où la part habituelle, qui suit les concurrents.

### Limites connues

- Les 8 dernières semaines reflètent aussi la stratégie appliquée à ce moment-là.
- Pour les nuits lointaines, il y a peu de ventes au même délai : le prix suit surtout les concurrents.
- Un groupe en option compte comme occupé, car WuBook a déjà retiré ses chambres de la vente.
- Les prix des concurrents relevés très tôt sont souvent plus hauts que les derniers : le prix des nuits lointaines suit ce biais.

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

## B. Glissant (la V2, remplacée par Prévision)

Codé et calculé à blanc fin décembre 2026, jamais envoyé à WuBook. Le code a été retiré le 30/12/2026 ; cette description suffit pour le refaire.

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
- Une échelle, un prix fixe ou `non` restent prioritaires : B ne donne alors aucun prix.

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

| Constante | Valeur | Si on l'augmente |
|---|---|---|
| `DROP_PER_ROOM` | 5 % | le prix rejoint plus vite le moins cher en cas de retard |
| `NO_DROP_BEFORE` | 30 jours | le prix peut baisser plus tôt |
| `NEARLY_FULL` | 85 % | un hôtel presque plein peut encore baisser |
| `ROOMS_TO_MEDIAN`, `ROOMS_TO_TOP` | 10, 20 chambres | le prix monte plus lentement en cas d'avance |
| `MIN_RISE_MEDIAN`, `MIN_RISE_TOP` | 1,2 et 1,4 | le prix monte plus haut quand le marché est bon marché |
| `WINDOW` | 14 jours | la comparaison est plus stable, mais mélange davantage les saisons |

Les 5 % par chambre ont été choisis le 29/12/2026. À 10 %, le prix rejoindrait le moins cher deux fois plus vite, donc plus près de A.

### Quand B ne donne pas de prix

B ne devine rien. Il ne donne aucun prix s'il manque :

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

- **Fêtes et événements.** A, B, C et une partie des chambres attendues de Prévision regardent 364 jours plus tôt : Pâques, un pont ou un salon n'y tombent pas à la même date. On pourrait comparer un salon au même salon, avec la table `evenement`. Non décidé.
- **Prudence loin de l'arrivée.** Avant J-14, les réservations déjà reçues prévoient mal le remplissage final. On pourrait réduire l'effet de l'écart quand la nuit est loin.
- **Vitesse des réservations.** Regarder les chambres vendues ces 3 derniers jours, pour réagir plus vite à une demande soudaine.
- **Plusieurs années.** Avec deux ou trois ans d'historique, faire la moyenne des années au lieu d'une seule.
- **Durée minimale de séjour.** Demander 2 nuits quand l'avance est forte, au lieu de seulement monter le prix.

## Comparer les stratégies

À chaque calcul, l'automate enregistre le prix des deux stratégies dans la table `prixstrategie` : une ligne par nuit, par stratégie et par jour. Seuls les prix de la stratégie appliquée partent vers WuBook. `python -m hotelrates.preview` montre ce qui partirait, sans rien envoyer.

Après 3 à 4 semaines, regarder les nuits passées :

1. **Les nuits où Prévision était plus chère.** Se sont-elles bien remplies quand même ? Si oui, la V1 vendait trop bas.
2. **Les nuits où Prévision était moins chère.** Sont-elles restées vides ? Si oui, la V1 vendait trop haut.
3. **Les prix surprenants.** Lire la raison, puis vérifier les concurrents de la nuit.

**Limite :** cette comparaison ne dit pas combien de clients auraient accepté l'autre prix, puisqu'ils ne l'ont pas vu. Pour le savoir, il faut appliquer chaque stratégie à tour de rôle, une semaine sur deux, pendant plusieurs mois.

## Limites connues de B

- Elle ne connaît qu'une seule année. Si l'an dernier était mauvais ou inhabituel, elle le prend quand même pour repère.
- **Elle est trop basse pendant les événements.** Constat du 29/12/2026 : pour les nuits de salon encore lointaines, elle est bien moins chère que la V1. Trois causes :
  - le salon ne tombe pas à la même date que l'an passé, et la moyenne sur 4 semaines efface son prix ;
  - sans avance, le prix part de l'an passé ou du moins cher, même si le reste du marché a déjà monté ;
  - une règle comme `50` s'ajoute alors à un prix de départ trop bas.

  D'ici là, garder une échelle ou un prix fixe pour ces nuits.
- Le concurrent le moins cher sert de plancher : un seul concurrent qui brade tire le prix vers le bas.
- Les annulations d'avant le PMS viennent d'un import unique depuis WuBook. Sans cet import, l'an passé est sous-compté et B est un peu trop optimiste.
