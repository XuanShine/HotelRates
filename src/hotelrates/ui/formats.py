"""Dates et montants affichés en français."""
from datetime import datetime, timedelta

import pandas as pd

DAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")
MONTHS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
FULL_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
FULL_MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
               "octobre", "novembre", "décembre")
NBSP = "\u00a0"  # garde l'unité sur la ligne du nombre
MISSING = "–"


def number(value, decimals=0, signed=False):
    if pd.isna(value):
        return MISSING
    value = round(value, decimals) + 0.0  # pas de « −0 »
    sign = "+" if signed and value > 0 else ""
    return sign + f"{value:,.{decimals}f}".replace(",", NBSP).replace(".", ",").replace("-", "−")


def euros(value, decimals=0, signed=False):
    return MISSING if pd.isna(value) else f"{number(value, decimals, signed)}{NBSP}€"


def percent(value, signed=False):
    return MISSING if pd.isna(value) else f"{number(value, 0, signed)}{NBSP}%"


def cents(value):
    """Décimales à afficher : aucune pour un prix rond."""
    return 0 if value == int(value) else 2


def plural(count, singular, plural=None):
    return f"{number(count)}{NBSP}{singular if abs(count) < 2 else plural or singular + 's'}"


def short_day(day, year=True):
    """sam. 26 déc. 2026"""
    text = f"{DAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"
    return f"{text} {day.year}" if year else text


def night_range(first, last):
    """Première et dernière nuit, sans répéter le mois et l'année en commun."""
    if first == last:
        return short_day(first)
    if (first.year, first.month) == (last.year, last.month):
        start = f"{DAYS[first.weekday()]} {first.day}"
    else:
        start = short_day(first, year=first.year != last.year)
    return f"{start} → {short_day(last)}"


def full_day(day):
    """samedi 26 décembre 2026"""
    first = "1er" if day.day == 1 else day.day
    return f"{FULL_DAYS[day.weekday()]} {first} {FULL_MONTHS[day.month - 1]} {day.year}"


def ago(moment, now=None):
    """il y a 4 min, puis l'heure, puis la date"""
    now = now or datetime.now()
    minutes = int((now - moment).total_seconds() // 60)
    if minutes < 1:
        return "à l'instant"
    if minutes < 60:
        return f"il y a {minutes}{NBSP}min"
    if moment.date() == now.date():
        return f"à {moment:%H:%M}"
    if moment.date() == now.date() - timedelta(days=1):
        return f"hier à {moment:%H:%M}"
    return f"le {moment:%d/%m/%Y} à {moment:%H:%M}"
