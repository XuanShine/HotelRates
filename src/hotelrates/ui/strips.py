"""Lignes de prix d'une nuit : calculs du Dashboard 3, sans NiceGUI."""
from html import escape
from math import ceil, floor

import pandas as pd

from ..database import my_hotel
from ..limits import outliers
from ..models import ADULTS
from . import data
from .charts import OTHERS
from .formats import FULL_MONTHS, euros, number
from .prices_page import SOURCES

OLD = pd.Timedelta(days=7)
HIGHLIGHT = "#c08a3e"
STEPS = (10, 20, 25, 50, 100, 200)
DEFAULT_AXIS = (50.0, 150.0)
HEIGHTS = (28, 50, 72)  # trois hauteurs fixes, la même pour un hôtel toutes les nuits


def night_rows(snapshot, nights, hotels, adults, readings, current, sent, since, has_room):
    """Une ligne par nuit : points des hôtels, médiane, mon prix et prix calculé."""
    nights = [pd.Timestamp(night).normalize() for night in nights]
    readings = _for_adults(readings, adults)
    current = _for_adults(current, adults)
    period = since
    since = _cutoff(since)
    public = data.compare(readings, since=since)
    mine_read = data.compare(current, since=since) if has_room and current is not None and not current.empty else pd.DataFrame(columns=data.COMPARE_COLUMNS)
    mine_sent = data.compare(sent, since=since) if sent is not None and not sent.empty else pd.DataFrame(columns=data.COMPARE_COLUMNS)
    public_by = {(pd.Timestamp(row["nuit"]).normalize(), row["hotel"]): row for row in public.to_dict("records")}
    read_by_night = {pd.Timestamp(row["nuit"]).normalize(): row for row in mine_read.to_dict("records")}
    sent_by_night = {pd.Timestamp(row["nuit"]).normalize(): row for row in mine_sent.to_dict("records")}
    calculated = data.calculated_prices(snapshot, adults, readings) if snapshot is not None else {}
    shown = [hotel.short for hotel in hotels]
    used = {hotel.short for hotel in hotels if hotel.concurrent}
    lanes = {hotel.short: HEIGHTS[index % 3] for index, hotel in enumerate(hotels)}
    table = _price_table(nights, shown, public_by)
    ignored_mask = outliers(table) if shown else pd.DataFrame()
    now = pd.Timestamp.now()
    snapshot_nights = snapshot.nights if snapshot is not None else None
    rows = []
    for night in nights:
        snapshot_row = snapshot_nights.loc[night] if snapshot_nights is not None and night in snapshot_nights.index else None
        marks, ignored = [], []
        no_offer, read = [], 0
        for hotel in hotels:
            reading = public_by.get((night, hotel.short))
            if reading is None:
                continue
            if hotel.concurrent:
                read += 1
                if pd.isna(reading["prix"]):
                    no_offer.append(hotel.short)
                    continue
            elif pd.isna(reading["prix"]):
                continue
            price = float(reading["prix"])
            if shown and bool(ignored_mask.loc[night, hotel.short]):
                ignored.append({"hotel": hotel.short, "price": price})
                continue
            read_at = reading["releve_le"]
            marks.append({
                "hotel": hotel.short,
                "price": price,
                "before": None if pd.isna(reading["before"]) else float(reading["before"]),
                "change": None if pd.isna(reading["change"]) else float(reading["change"]),
                "read_at": read_at,
                "source": reading["source"],
                "old": bool(now - pd.Timestamp(read_at) > OLD),
                "used": hotel.short in used,
            })
        competitor_prices = [mark["price"] for mark in marks if mark["used"]]
        median = float(pd.Series(competitor_prices).median()) if competitor_prices else None
        low = min(competitor_prices) if competitor_prices else None
        high = max(competitor_prices) if competitor_prices else None
        mine = _mine(night, adults, has_room, snapshot_row, read_by_night.get(night), sent_by_night.get(night))
        diff = None
        if mine is not None and median:
            diff = (mine["price"] / median - 1) * 100
        if snapshot is None or night not in calculated:
            calc, calc_known = None, False
        else:
            calc, calc_known = calculated[night], True
        rows.append({
            "night": night,
            "event": "" if snapshot_row is None else (snapshot_row["event"] or ""),
            "weekend": night.weekday() in (4, 5),
            "occupancy": None if snapshot_row is None or pd.isna(snapshot_row["occupancy"]) else float(snapshot_row["occupancy"]),
            "target": None if snapshot_row is None or pd.isna(snapshot_row["target"]) else float(snapshot_row["target"]),
            "free": None if snapshot_row is None or pd.isna(snapshot_row["free"]) else float(snapshot_row["free"]),
            "rule": "" if snapshot_row is None else (snapshot_row["rule"] or ""),
            "mine": mine,
            "calculated": calc,
            "calculated_known": calc_known,
            "marks": marks,
            "ignored": ignored,
            "median": median,
            "low": low,
            "high": high,
            "diff": diff,
            "no_offer": no_offer,
            "read": read,
            "period": _period_label(period),
            "lanes": lanes,
        })
    return rows


def axis(rows):
    """(bas, haut, graduations) commun à toutes les lignes."""
    prices = _displayed_prices(rows)
    if not prices:
        low, high = DEFAULT_AXIS
    else:
        low = float(floor(min(prices) / 10) * 10)
        high = float(ceil(float(pd.Series(prices).quantile(0.97)) / 10) * 10)
        if high - low < 40:
            high = low + 40
    return low, high, _ticks(low, high)


def position(price, low, high):
    """Place d'un prix sur l'axe, de 0 à 100, bornée."""
    if high <= low:
        return 0.0
    return max(0.0, min(100.0, 100.0 * (float(price) - low) / (high - low)))


def weeks(rows):
    """Groupes lundi–dimanche, avec occupation moyenne et écart médian."""
    groups = []
    current = None
    for row in rows:
        night = pd.Timestamp(row["night"])
        monday = (night - pd.Timedelta(days=night.weekday())).normalize()
        if current is None or current["monday"] != monday:
            current = {"monday": monday, "rows": []}
            groups.append(current)
        current["rows"].append(row)
    for group in groups:
        occupancies = [row["occupancy"] for row in group["rows"] if row["occupancy"] is not None]
        diffs = [row["diff"] for row in group["rows"] if row["diff"] is not None]
        monday = group["monday"]
        group["label"] = f"Semaine du {monday.day} {FULL_MONTHS[monday.month - 1]}"
        group["occupancy"] = float(pd.Series(occupancies).mean()) if occupancies else None
        group["diff"] = float(pd.Series(diffs).median()) if diffs else None
    return groups


def night_detail(night, hotels, readings, current, since):
    """Tableau du panneau : chaque hôtel, prix pour 1 à 4 personnes."""
    night = pd.Timestamp(night).normalize()
    since = _cutoff(since)
    readings = readings if readings is not None else pd.DataFrame()
    current = current if current is not None else pd.DataFrame()
    if not readings.empty and "nuit" in readings:
        readings = readings[pd.to_datetime(readings["nuit"]).dt.normalize() == night]
    if not current.empty and "nuit" in current:
        current = current[pd.to_datetime(current["nuit"]).dt.normalize() == night]
    mine_short = my_hotel().short
    others = [hotel for hotel in hotels if not hotel.mon_hotel]
    lines = []
    for hotel in others:
        lines.append(_detail_line(hotel.short, hotel.short, readings, night, since))
    public = readings[readings["hotel"] == mine_short] if not readings.empty and "hotel" in readings else pd.DataFrame()
    mine_line = _detail_line("Mon prix", mine_short, current, night, since)
    public_line = _detail_line("Mon prix public", mine_short, public, night, since)
    has_mine = any(cell["status"] != "never" for cell in mine_line["cells"].values())
    has_public = any(cell["status"] != "never" for cell in public_line["cells"].values())
    if has_mine:
        lines.append(mine_line)
    if has_public:
        lines.append(public_line)
    if not has_mine and not has_public:
        lines.append(mine_line)
    return sort_detail(lines, adults=2)


def strip_html(row, axis_spec, highlighted):
    """HTML de la ligne de prix d'une nuit. Les textes des données sont échappés."""
    low, high, ticks = axis_spec
    period = escape(row.get("period") or "")
    parts = ['<div class="strip-line">']
    for tick in ticks:
        left = position(tick, low, high)
        parts.append(f'<span class="strip-grid" style="left:{left:.3f}%"></span>')
    if row["low"] is not None and row["high"] is not None:
        left = position(row["low"], low, high)
        right = position(row["high"], low, high)
        width = max(0.0, right - left)
        parts.append(f'<span class="strip-band" style="left:{left:.3f}%;width:{width:.3f}%"></span>')
    if row["median"] is not None:
        left = position(row["median"], low, high)
        parts.append(f'<span class="strip-median" style="left:{left:.3f}%" title="Médiane des concurrents"></span>')
    if not row["marks"] and not row["ignored"]:
        parts.append('<span class="strip-empty">pas encore relevé</span>')
    else:
        parts.extend(_mark_html(row, low, high, highlighted, period))
    mine = row.get("mine")
    calc = row.get("calculated") if row.get("calculated_known") else None
    mine_price = None if mine is None else mine.get("price")
    calc_price = calc if row.get("calculated_known") and calc is not None else None
    mine_left = None if mine_price is None else _pin_left(mine_price, low, high)
    calc_left = None if calc_price is None else _pin_left(calc_price, low, high)
    if mine_left is not None:
        extra = " strip-mine-edge" if mine_price > high else ""
        parts.append(
            f'<span class="strip-mine{extra}" style="left:{mine_left:.3f}%" title="Mon prix {escape(euros(mine_price, 2))}"></span>'
        )
    if calc_left is not None:
        same = mine_left is not None and abs(calc_left - mine_left) < 0.4
        extra = " strip-calc-over" if same else ""
        extra += " strip-calc-edge" if calc_price > high else ""
        parts.append(
            f'<span class="strip-calc{extra}" style="left:{calc_left:.3f}%" title="Prix calculé {escape(euros(calc_price, 2))}"></span>'
        )
    edge = _grouped_edge(row, low, high, highlighted)
    if edge:
        parts.append(edge)
    parts.append("</div>")
    return "".join(parts)


def _cutoff(since):
    if since is None:
        return None
    if isinstance(since, pd.Timedelta):
        return pd.Timestamp.now() - since
    return pd.Timestamp(since)


def _for_adults(readings, adults):
    if readings is None or readings.empty:
        return pd.DataFrame()
    if "adulte" in readings.columns:
        return readings[readings["adulte"] == adults]
    return readings


def _price_table(nights, hotels, public_by):
    data_cols = {
        hotel: [
            float("nan")
            if (reading := public_by.get((night, hotel))) is None or pd.isna(reading["prix"])
            else float(reading["prix"])
            for night in nights
        ]
        for hotel in hotels
    }
    return pd.DataFrame(data_cols, index=pd.Index(nights, name="nuit"))


def _mine(night, adults, has_room, snapshot_row, read_row, sent_row):
    if has_room and read_row is not None and pd.notna(read_row["prix"]):
        return {
            "price": float(read_row["prix"]),
            "change": None if pd.isna(read_row["change"]) else float(read_row["change"]),
            "read_at": read_row["releve_le"],
            "origin": "lu dans WuBook",
        }
    if adults != 2:
        return None
    price = None
    if snapshot_row is not None and pd.notna(snapshot_row["price"]):
        price = float(snapshot_row["price"])
    elif sent_row is not None and pd.notna(sent_row["prix"]):
        price = float(sent_row["prix"])
    if price is None:
        return None
    change = None if sent_row is None or pd.isna(sent_row["change"]) else float(sent_row["change"])
    read_at = None if sent_row is None else sent_row["releve_le"]
    return {"price": price, "change": change, "read_at": read_at, "origin": "envoyé à WuBook"}


def _period_label(since):
    if since is None:
        return data.PERIOD_LABELS["Tous"]
    if isinstance(since, pd.Timedelta):
        for key, delta in data.PERIODS.items():
            if delta == since:
                return data.PERIOD_LABELS[key]
        return ""
    return ""


def _displayed_prices(rows):
    prices = []
    for row in rows:
        for mark in row["marks"]:
            prices.append(mark["price"])
        mine = row.get("mine")
        if mine is not None and mine.get("price") is not None:
            prices.append(mine["price"])
        if row.get("calculated_known") and row.get("calculated") is not None:
            prices.append(row["calculated"])
    return prices


def _ticks(low, high):
    span = high - low
    chosen = STEPS[-1]
    for step in STEPS:
        ticks = _ticks_for(low, high, step)
        if 4 <= len(ticks) <= 8:
            chosen = step
            break
        if len(ticks) > 8:
            chosen = step
    ticks = _ticks_for(low, high, chosen)
    if len(ticks) < 2:
        ticks = [low, high]
    if span <= 0:
        return [low]
    return ticks


def _ticks_for(low, high, step):
    ticks = []
    value = float(low)
    while value <= high + 1e-9:
        ticks.append(float(value))
        value += step
    if ticks and ticks[-1] < high and high - ticks[-1] >= step:
        ticks.append(float(high))
    return ticks


def _detail_line(name, hotel, readings, night, since):
    cells = {adults: _detail_cell(hotel, readings, night, adults, since) for adults in ADULTS}
    return {"name": name, "hotel": hotel, "cells": cells}


def _detail_cell(hotel, readings, night, adults, since):
    empty = {"status": "never", "price": None, "change": None, "read_at": None, "source": None}
    if readings is None or readings.empty:
        return empty
    sub = readings
    if "hotel" in sub:
        sub = sub[sub["hotel"] == hotel]
    if "adulte" in sub:
        sub = sub[sub["adulte"] == adults]
    if "nuit" in sub:
        sub = sub[pd.to_datetime(sub["nuit"]).dt.normalize() == night]
    if sub.empty:
        return empty
    compared = data.compare(sub, since=since)
    if compared.empty:
        last = sub.iloc[-1]
        price = None if pd.isna(last["prix"]) else float(last["prix"])
        return {
            "status": "no_offer" if price is None else "price",
            "price": price,
            "change": None,
            "read_at": last["releve_le"],
            "source": last["source"],
        }
    row = compared.iloc[-1]
    price = None if pd.isna(row["prix"]) else float(row["prix"])
    return {
        "status": "no_offer" if price is None else "price",
        "price": price,
        "change": None if pd.isna(row["change"]) else float(row["change"]),
        "read_at": row["releve_le"],
        "source": row["source"],
    }


def sort_detail(lines, adults):
    """Hôtels du moins cher au plus cher pour ce nombre d'adultes, les sans-prix à la fin."""
    priced = [line for line in lines if line["cells"][adults]["price"] is not None]
    missing = [line for line in lines if line["cells"][adults]["price"] is None]
    priced.sort(key=lambda line: (line["cells"][adults]["price"], line["name"]))
    return priced + missing


def _pin_left(price, low, high):
    if price > high:
        return 100.0
    return position(price, low, high)


def _grouped_edge(row, low, high, highlighted):
    prices = [mark["price"] for mark in row["marks"] if mark["price"] > high]
    mine = row.get("mine")
    if mine is not None and mine.get("price") is not None and mine["price"] > high:
        prices.append(mine["price"])
    if row.get("calculated_known") and row.get("calculated") is not None and row["calculated"] > high:
        prices.append(row["calculated"])
    if not prices:
        return ""
    distinct = sorted({round(price, 2) for price in prices})
    text = " · ".join(number(price) for price in distinct)
    low_class = ""
    if highlighted:
        for mark in row["marks"]:
            if mark["hotel"] == highlighted and _pin_left(mark["price"], low, high) > 80:
                low_class = " strip-edge-low"
                break
    return f'<span class="strip-edge{low_class}">{escape(text)} ›</span>'


def _mark_html(row, low, high, highlighted, period):
    lanes = row.get("lanes") or {}
    groups = {}
    for mark in row["marks"]:
        height = lanes.get(mark["hotel"], HEIGHTS[0])
        key = (round(mark["price"]), height)
        groups.setdefault(key, []).append(mark)
    html = []
    for (_rounded, height), marks in groups.items():
        html.extend(_one_group(marks, height, low, high, highlighted, period))
    return html


def _one_group(marks, height, low, high, highlighted, period):
    html = []
    lead = marks[0]
    price = lead["price"]
    left = _pin_left(price, low, high)
    names = [mark["hotel"] for mark in marks]
    tips = [_tip(mark, period) for mark in marks]
    title = escape(" · ".join(tips), quote=True)
    highlight = highlighted in names
    old = all(mark["old"] for mark in marks)
    wide = len(marks) > 1
    classes = ["strip-dot"]
    if old:
        classes.append("strip-dot-old")
    if highlight:
        classes.append("strip-dot-hi")
    if wide:
        classes.append("strip-dot-wide")
    if price > high:
        classes.append("strip-dot-edge")
    color = HIGHLIGHT if highlight else OTHERS
    size = 14 if highlight else (12 if wide else 10)
    for mark in marks:
        before = mark.get("before")
        if before is None or abs(round(mark["price"]) - round(before)) < 1:
            continue
        bleft = _pin_left(before, low, high)
        start, end = sorted((bleft, left))
        way = "up" if mark["price"] > before else "down"
        html.append(
            f'<span class="strip-trail strip-trail-{way}" style="left:{start:.3f}%;width:{max(end - start, 0):.3f}%;top:{height}%"></span>'
        )
    label = ""
    if highlight and price <= high:
        align = "strip-hi-right" if left >= 90 else ("strip-hi-left" if left <= 10 else "")
        label = f'<span class="strip-hi-price {align}">{escape(euros(price))}</span>'
    html.append(
        f'<span class="strip-hit" style="left:{left:.3f}%;top:{height}%" title="{title}">'
        f'<span class="{" ".join(classes)}" style="width:{size}px;height:{size}px;background:{color}"></span>'
        f"{label}</span>"
    )
    return html


def _tip(mark, period):
    source = SOURCES.get(mark["source"], mark["source"] or "")
    read_at = pd.Timestamp(mark["read_at"])
    parts = [f"{mark['hotel']} : {euros(mark['price'])}"]
    change = mark.get("change")
    if change is not None and round(change):
        when = f" en {period}" if period and period != data.PERIOD_LABELS["Tous"] else ""
        if period == data.PERIOD_LABELS["Tous"]:
            when = " depuis le premier relevé"
        parts.append(f"{euros(change, signed=True)}{when}")
    parts.append(f"relevé le {read_at:%d/%m} à {read_at:%H:%M} ({source})")
    return ", ".join(parts)
