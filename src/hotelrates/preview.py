"""Montre ce que l'automate enverrait, sans rien envoyer ni modifier.

python -m hotelrates.preview
"""
import os
import tempfile
from pathlib import Path

import pandas as pd

from . import dispo, history, nights, price
from .database import fill_database
from .paths import db_path
from .wubook_api import SOLD_ROOM, fetch_prices


def _known_price(value):
    """Prix en place utilisable, ou None s'il est absent, illisible ou trop bas."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(amount) or amount < 0.01:
        return None
    return amount


def _current_prices(nights_index):
    """Prix en place de la chambre 2C, lecture seule. Les clés WuBook sont des textes."""
    raw = fetch_prices(
        nights_index[0].strftime("%d/%m/%Y"),
        nights_index[-1].strftime("%d/%m/%Y"),
        [SOLD_ROOM],
    )
    values = raw.get(str(SOLD_ROOM)) or []
    return pd.Series(values, index=nights_index[:len(values)]).reindex(nights_index)


def compute():
    """Nuits dont le prix changerait, et résumé. N'envoie rien et n'écrit pas dans la base d'origine."""
    original = db_path()
    previous = os.environ.get("DATA_DIR")
    with tempfile.TemporaryDirectory(prefix="hotelrates-preview-") as folder:
        copy = Path(folder) / "hotelrates.db"
        if original.exists() and original.stat().st_size:
            copy.write_bytes(history.backup())
        try:
            os.environ["DATA_DIR"] = folder
            fill_database()
            loaded = nights.load_nights(dispo.free_rooms(), nights.read_closed_rooms())
            releves = history.public_prices(loaded.index[0], loaded.index[-1], adults=2)
            computed = price.calcul_prix(loaded, price.prix_concurrents(releves, loaded.index))
            current = _current_prices(computed.index)
        finally:
            # Avant la suppression du dossier temporaire.
            if previous is None:
                os.environ.pop("DATA_DIR", None)
            else:
                os.environ["DATA_DIR"] = previous

    rows = []
    unchanged = rising = falling = missing = unknown_placed = 0
    gaps = []
    for night, row in computed.iterrows():
        wanted = row["prix"]
        if pd.isna(wanted):
            missing += 1
            continue
        wanted = float(wanted)
        placed = _known_price(current.loc[night] if night in current.index else None)
        if placed is not None and abs(placed - wanted) < 0.005:
            unchanged += 1
            continue
        gap = None if placed is None else wanted - placed
        if placed is None:
            unknown_placed += 1
        elif gap > 0:
            rising += 1
        else:
            falling += 1
        if gap is not None:
            gaps.append(abs(gap))
        rows.append({
            "nuit": night,
            "regle": row["maj"] or "",
            "evenement": row["event"] or "",
            "en_place": placed,
            "calcule": wanted,
            "ecart": gap,
        })
    summary = {
        "calculees": int(computed["prix"].notna().sum()),
        "inchangees": unchanged,
        "hausse": rising,
        "baisse": falling,
        "sans_prix": missing,
        "sans_prix_en_place": unknown_placed,
        "ecart_median": float(pd.Series(gaps).median()) if gaps else None,
        "ecart_maximal": float(max(gaps)) if gaps else None,
    }
    changes = pd.DataFrame(rows)
    if not changes.empty:
        for column in ("en_place", "ecart"):
            changes[column] = pd.Series(
                [None if value is None or pd.isna(value) else value for value in changes[column]],
                index=changes.index,
                dtype=object,
            )
    return changes, summary


def _euros(value):
    return "–" if value is None or pd.isna(value) else f"{value:.2f}"


def show(changes, summary):
    """Tableau texte des nuits dont le prix changerait, puis le résumé."""
    if changes.empty:
        print("Aucun prix ne changerait.")
    else:
        print(f"{'Nuit':<12} {'Règle':<12} {'Événement':<28} {'En place':>10} {'Calculé':>10} {'Écart':>8}")
        for row in changes.itertuples():
            print(
                f"{row.nuit:%d/%m/%Y}  {str(row.regle):<12} {str(row.evenement)[:28]:<28} "
                f"{_euros(row.en_place):>10} {_euros(row.calcule):>10} {_euros(row.ecart):>8}"
            )
    print(
        f"Nuits calculées : {summary['calculees']}, inchangées : {summary['inchangees']}, "
        f"en hausse : {summary['hausse']}, en baisse : {summary['baisse']}, "
        f"sans prix calculé : {summary['sans_prix']}, "
        f"sans prix en place : {summary['sans_prix_en_place']}, "
        f"écart médian : {_euros(summary['ecart_median'])}, écart maximal : {_euros(summary['ecart_maximal'])}"
    )


def main():
    show(*compute())


if __name__ == "__main__":
    main()
