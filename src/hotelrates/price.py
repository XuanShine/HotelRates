#!/usr/bin/env python
# coding: utf-8

# TODO: utiliser les prix des avions, les recherches google, les flux événements de l'office du tourisme de Grasse
# TODO: tester les "maj"
# TODO: fixer les chemins relatifs
# TODO: permettre la configuration du PACE aisément
# TODO:
# Concepte de booking curve (selon l'historique des réservations)
# Scrape les disponibilités des concurrents et stocker
# Scrape les prix des concurrents et stocker"""


# Taux de remplissage: Faible, Moyen, Fort, Critique

# Montée en charge
# Pace (Matrice des seuils)

"""Phase 1 : Le Socle (J-90 et plus)
​Objectif : Assurer une base de sécurité (couvrir les coûts fixes).
​Si "Faible" : On ne panique pas, c'est trop tôt. On maintient les prix publics, on ouvre les promotions "Early Bird" (Réservez tôt, moins cher, non remboursable).
​Si "Fort" (> 40%) : Attention ! Vous vendez trop vite et trop peu cher. Action : Augmentez le prix de base (+15%) et fermez les tarifs "Corporate" ou "Groop" bon marché.
​Phase 2 : Le Yielding Actif (J-21 à J-60)
​Objectif : Optimiser le prix moyen. C'est là que le vrai jeu commence.
​Si "Faible" (Retard) : Il faut stimuler. Lancez une "Flash Sale" ou une offre packagée (Chambre + Petit-déj inclus) pour augmenter la valeur perçue sans casser le prix sec.
​Si "Fort" (Avance) : Vous êtes en position de force. Alignez-vous sur le concurrent le plus cher de votre set. Refusez les séjours d'une seule nuit (Minimum Stay 2 nuits) pour optimiser le planning.
​Phase 3 : L'Optimisation Finale (J-0 à J-14)
​Objectif : Remplir les trous ou maximiser la marge pure.
​Si "Faible" (< 60%) : C'est l'alerte rouge. C'est le moment d'ouvrir les vannes sur les OTAs (Booking/Expedia) avec des promos de dernière minute ("Last Minute Deal"). Mieux vaut vendre à -20% que de laisser la chambre vide (tant qu'on est au-dessus du coût variable).
​Si "Critique" (> 90%) : Fermez les canaux de vente coûteux (Booking.com prend 17% de commission). Gardez les dernières chambres uniquement pour votre site web en direct et vendez-les au prix fort ("Rack Rate").

​1. Levier Tarifaire (Le Prix)
​C'est le levier le plus évident, mais attention à ne pas détruire votre image de marque.
​Pour accélérer (Retard) :
​Promotions Opaque : Activez les promos "Mobiles" ou "Genius" sur Booking.com. Cela baisse le prix pour des segments spécifiques sans afficher un prix barré public à tout le monde.
​Offres Packagées : "3 nuits pour le prix de 2" ou "Petit-déjeuner offert". Vous maintenez votre ADR (Prix moyen) facial, mais vous baissez le coût réel pour le client.
​Pour freiner (Avance) :
​Monter le BAR (Best Available Rate) : Augmentez le prix de 10€ à 20€.
​Fermer les tarifs réduits : Bloquez les tarifs "Non Remboursable" (souvent -10%) pour ne laisser que le tarif Flexible (plus cher).
​2. Levier de Restrictions (Inventory Control)
​C'est souvent plus puissant que le prix.
​Pour accélérer (Retard) :
​Lever le MLOS (Minimum Length of Stay) : Si vous imposiez 2 nuits minimum, passez à 1 nuit.
​Accepter le "Samedis isolés" : Souvent, les hôteliers bloquent les arrivées le samedi pour éviter les séjours d'une nuit qui bloquent le week-end. Si vous êtes en retard : ouvrez tout.
​Pour freiner (Avance) :
​Imposer un MLOS : "2 nuits minimum". Cela filtre les clients "parasites" qui prennent juste le samedi soir (et empêchent de vendre le vendredi-samedi).
​CTA (Closed to Arrival) : Interdire d'arriver le jour J, forçant les gens à arriver la veille.
​3. Levier de Distribution (Les Canaux)
​Gérez où vous vendez.
​Pour accélérer (Retard) :
​Ouvrir tous les canaux : Expedia, Booking, HotelTonight (pour le last minute).
​Surcommissionner (Visibility Booster) : Payer 20% de commission au lieu de 17% sur Booking.com pour remonter en haut de page temporairement.
​Pour freiner (Avance) :
​Fermer les OTAs coûteux : Si vous êtes presque complet, fermez Expedia et Booking. Ne gardez que votre Site Web (0% commission) et le téléphone. C'est là que vous faites votre marge nette.

​Une fois que vous avez cette colonne Pickup, vous pouvez affiner votre stratégie :
​Pickup Nul (0) : Calme plat.
​Action : Si ça dure depuis 3 jours \rightarrow Baisse de prix.
​Pickup Positif fort (> 3/jour) : Demande forte soudaine.
​Action : Monter le prix immédiatement pour les chambres restantes.
​Pickup Négatif (Annulations) : Attention.
​Action : Vérifiez si un concurrent n'a pas cassé ses prix, incitant vos clients à annuler pour aller ailleurs.
"""



import json

import numpy as np
import pandas as pd
from loguru import logger

from .database import competitors
from .limits import describe_dates, outliers, price_bounds

SANS_OFFRE = pd.Timedelta(days=14)  # un prix suivi d'une absence d'offre ne compte plus au-delà
TROU_MAX = 3  # nuits sans prix comblées par la voisine
PRIX_MIN_PAR_NUIT = 3  # en dessous, un prix ne se calcule pas pendant que les nuits nouvelles sont relevées

def calcul_price(ecart_TO, echelle_a_comparer:list, prix_min):
    """Prix entre le moins cher (écart -25) et le plus cher (écart +15) de l'échelle, jamais sous `prix_min`.

    NaN si l'écart est inconnu ou si l'échelle n'a aucun prix.
    """
    echelle_a_comparer = [
        x for x in echelle_a_comparer
        if isinstance(x, (int, float)) and not np.isnan(x)
    ]
    if not echelle_a_comparer or np.isnan(ecart_TO):
        return np.nan
    # echelle_a_comparer: prix des concurrent
    ecarts = np.linspace(-25, 15, len(echelle_a_comparer)).tolist()
    prix_conseille = max(prix_min, np.interp(ecart_TO, ecarts, sorted(echelle_a_comparer)))
    return prix_conseille

def calcul_ecart(jours_restants, libre, dispo):
    if dispo == 0:
        return 0
    _, _, _, _, ecart = evaluer_performance_booking(jours_restants, to_actuel=(dispo-libre)/dispo*100)
    return ecart


def evaluer_performance_booking(jours_restants, to_actuel):
    """
    Définit si on est en retard ou en avance selon la date.
    jours_restants : int (ex: 30)
    to_actuel : float (ex: 45.0 pour 45%)
    Lead Time (Jours avant arrivée) TO Cible (Occupancy) Commentaire
    J-90                              10% - 15% Base de contrats corporate / Congrès.
    J-60                              20% - 30% Les organisateurs d'événements.
    J-30                              40% - 50% Le socle est posé.
    J-14                              60% - 70% Accélération forte.
    J-7                               75% - 85% Les déplacements pro se confirment.
    J-3                               85% - 95% Dernières minutes business (Prix fort).
    J-0                               95% - 100% Complet
    """

    # 1. Définition de la courbe idéale (Objectif de remplissage à J-x)
    # À J-90 on veut 15%, à J-30 on veut 40%, à J-0 on veut 95%
    # On utilise l'interpolation pour avoir un chiffre précis pour chaque jour
    x_days =   [90, 60, 30, 14, 7,  3,   0]
    y_target = [10, 20, 40, 60, 75, 85, 95]
    # Équivalent chambres réservées 
    #          [3,  6,  13, 19, 24, 27, 30]

    # Calcul de l'objectif théorique pour aujourd'hui
    target_to = np.interp(jours_restants, x_days[::-1], y_target[::-1])

    # 2. Comparaison (L'écart ou "Pick-up gap")
    ecart = to_actuel - target_to

    # 3. Décision Stratégique
    if ecart < -10:
        statut = "RETARD CRITIQUE"
        action = "Action : Baisser prix / Ouvrir Promos / Flash Sales"
        facteur_prix = -0.10
    elif ecart < -5:
        statut = "Léger Retard"
        action = "Action : S'aligner sur le concurrent le moins cher"
        facteur_prix = -0.05
    elif ecart > 15:
        statut = "AVANCE FORTE"
        action = "Action : Monter prix (+15%) / Restreindre conditions (Non-Remboursable)"
        facteur_prix = +0.15
    elif ecart > 5:
        statut = "Légère Avance"
        action = "Action : Monter prix (+5%)"
        facteur_prix = +0.05
    else:
        statut = "Dans la cible (On Pace)"
        action = "Action : Suivre le marché (Concurrents médians)"
        facteur_prix = 0.0

    return statut, round(target_to, 1), action, facteur_prix, round(ecart, 0)


def _fill_holes(series):
    """Comble une suite d'au plus TROU_MAX nuits sans prix par la nuit précédente, à défaut la suivante."""
    values = series.to_numpy(dtype=float, copy=True)
    length = len(values)
    index = 0
    while index < length:
        if not np.isnan(values[index]):
            index += 1
            continue
        end = index
        while end < length and np.isnan(values[end]):
            end += 1
        if end - index <= TROU_MAX:
            if index > 0 and not np.isnan(values[index - 1]):
                values[index:end] = values[index - 1]
            elif end < length:
                values[index:end] = values[end]
        index = end
    return pd.Series(values, index=series.index)


def prix_concurrents(releves, nuits, maintenant=None):
    """Prix des concurrents retenus pour le calcul. NaN : écarté.

    `releves` : relevés publics triés du plus ancien au plus récent (colonnes de PrixHotel).
    `nuits` : DatetimeIndex continu.
    """
    noms = competitors()
    maintenant = pd.Timestamp.now() if maintenant is None else pd.Timestamp(maintenant)
    prix = pd.DataFrame(np.nan, index=nuits, columns=noms, dtype=float)
    if releves is not None and not releves.empty and noms:
        table = releves.copy()
        table["nuit"] = pd.to_datetime(table["nuit"])
        table["releve_le"] = pd.to_datetime(table["releve_le"])
        table = table[table["hotel"].isin(noms)]
        last = table.drop_duplicates(["nuit", "hotel"], keep="last")
        priced = table.dropna(subset=["prix"]).drop_duplicates(["nuit", "hotel"], keep="last")
        if not priced.empty:
            last_price = priced.pivot(index="nuit", columns="hotel", values="prix")
            last_price_at = priced.pivot(index="nuit", columns="hotel", values="releve_le")
            last_offer = last.pivot(index="nuit", columns="hotel", values="prix")
            last_offer = last_offer.reindex(index=last_price.index, columns=last_price.columns)
            last_price_at = last_price_at.reindex(index=last_price.index, columns=last_price.columns)
            # Dernière lecture avec prix, ou sans offre depuis 14 jours au plus.
            keep = last_offer.notna() | ((maintenant - last_price_at) <= SANS_OFFRE)
            prix = last_price.where(keep).reindex(index=nuits, columns=noms).astype(float)
    aberrants = outliers(prix)
    for hotel in noms:
        if hotel in aberrants and aberrants[hotel].any():
            logger.warning(f"{hotel}: prix aberrant ignoré le {describe_dates(prix.index[aberrants[hotel]])}")
    prix = prix.mask(aberrants)
    for hotel in noms:
        prix[hotel] = _fill_holes(prix[hotel])
    needed = min(PRIX_MIN_PAR_NUIT, len(noms))
    too_few = prix.notna().sum(axis=1) < needed
    prix.loc[too_few] = np.nan
    return prix


def prix_selon_maj(maj, ecart_TO, concurrents, prix_min):
    """Prix d'une nuit selon la colonne `maj`. NaN : garder le prix en place.

    vide : suit les concurrents
    nombre : idem, puis N % : 10 -> prix * 1.10
    liste : [75, 100, 150] -> ignore le prix des concurrents, utilise la liste à la place
    autre texte ("non") : prix figé
    """
    texte = "" if pd.isna(maj) else str(maj).strip()
    if texte.startswith("["):
        try:
            return calcul_price(ecart_TO, json.loads(texte), prix_min)
        except ValueError:  # liste mal écrite
            return np.nan
    pourcentage = pd.to_numeric(texte or 0, errors="coerce")
    return (1 + pourcentage / 100) * calcul_price(ecart_TO, concurrents, prix_min)


def calcul_prix(nuits, concurrents):
    """Ajoute `ecart_TO` et `prix`. NaN : le prix en place est laissé. `non` n'envoie rien."""
    now = pd.Timestamp.now().normalize()
    result = nuits.copy()
    occupation = result[["libre", "dispo"]].apply(pd.to_numeric, errors="coerce")
    result["ecart_TO"] = [
        calcul_ecart((nuit - now).days, libre, dispo)
        for nuit, libre, dispo in occupation.itertuples()
    ]
    prix_min, prix_max = price_bounds()
    prix = pd.Series(
        [
            prix_selon_maj(
                maj, ecart_TO,
                concurrents.loc[nuit].tolist() if nuit in concurrents.index else [],
                prix_min,
            )
            for nuit, maj, ecart_TO in zip(result.index, result["maj"], result["ecart_TO"])
        ],
        index=result.index,
        dtype=float,
    ).clip(prix_min, prix_max).round(2)

    fige = result["maj"].fillna("").astype(str).str.strip().str.lower() == "non"
    a_verifier = result.index[prix.isna() & ~fige]
    if len(a_verifier):
        logger.warning(
            "Prix laissé tel quel, vérifier Dispo, Libre, maj et les concurrents: "
            f"{describe_dates(a_verifier)}"
        )
    result["prix"] = prix
    return result
