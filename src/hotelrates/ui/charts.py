"""Graphiques ECharts : mon prix se détache en couleur, les concurrents restent en gris."""
import json
from html import escape

import pandas as pd

from ..models import STRATEGIES
from .formats import DAYS, FULL_DAYS, MONTHS, euros, percent, short_day

MINE = "#1f4e5f"
OTHERS = "#7c8ba1"
STRATEGY_COLORS = {"v1": "#c2701c", "prevision": "#6d5bd0"}
TEXT = "#1e293b"
MUTED = "#5b6b82"
GRID = "#e8ecf1"
EVENT = "#f7efe3"
BAND = "rgba(124, 139, 161, 0.16)"
FONT = '"Inter", "Segoe UI", system-ui, sans-serif'
# Légendes : (forme, couleur, texte)
PRICES_LEGEND = (
    ("line", MINE, "Mon prix"), ("line", OTHERS, "Concurrents, médiane"),
    ("area", BAND, "Concurrents, du moins cher au plus cher"), ("area", EVENT, "Événement"),
)
WEEKDAYS_LEGEND = (("bar", MINE, "Mon prix"), ("bar", OTHERS, "Concurrents, médiane"))


def prices(nights):
    """Mon prix, nuit par nuit, dans la fourchette des concurrents. `nights` vient de data.Snapshot."""
    days = list(nights.index)
    tips = [
        _tip(short_day(day), night.event, [
            (MINE, "Mon prix", euros(night.price, 2)),
            (OTHERS, "Concurrents, médiane", euros(night.median)),
            (None, "Du moins cher au plus cher", f"{euros(night.low)} à {euros(night.high)}"),
            (None, "Occupation", percent(night.occupancy)),
        ])
        for day, night in zip(days, nights.itertuples())
    ]
    band = {"type": "line", "stack": "band", "symbol": "none", "silent": True, "lineStyle": {"opacity": 0}, "z": 1}
    return _options(days, [
        _line("Mon prix", nights["price"], MINE, tips, z=4),
        _line("Concurrents, médiane", nights["median"], OTHERS, z=3),
        band | {"name": "low", "data": _values(nights["low"])},
        band | {"name": "high", "data": _values(nights["high"] - nights["low"]), "areaStyle": {"color": BAND}},
        _event_bands(nights["event"]),
    ])


def strategies_legend(shown):
    """Entrées de `theme.legend` pour le graphique des stratégies."""
    return (
        ("line", MINE, "Prix envoyé"),
        *(("line", STRATEGY_COLORS[key], STRATEGIES[key]) for key in shown),
        ("line", OTHERS, "Concurrents, médiane"),
        ("area", EVENT, "Événement"),
    )


def strategies(nights, shown):
    """Prix envoyé face aux stratégies affichées et à la médiane des concurrents."""
    days = list(nights.index)
    tips = [
        _tip(short_day(day), row.event, [
            (MINE, "Prix envoyé", euros(row.sent, 2)),
            *(
                (STRATEGY_COLORS[key], STRATEGIES[key], euros(getattr(row, f"price_{key}"), 2))
                for key in shown
            ),
            (OTHERS, "Concurrents, médiane", euros(row.median)),
        ])
        for day, row in zip(days, nights.itertuples())
    ]
    series = [
        _line("Prix envoyé", nights["sent"], MINE, tips, z=5),
        *(
            _line(STRATEGIES[key], nights[f"price_{key}"], STRATEGY_COLORS[key], z=4)
            for key in shown
        ),
        _line("Concurrents, médiane", nights["median"], OTHERS, z=3),
        _event_bands(nights["event"]),
    ]
    return _options(days, series)


def evolution(by_day, highlighted):
    """Prix d'une même nuit au fil des relevés. `by_day` : une ligne par jour, une colonne par hôtel."""
    days = list(by_day.index)
    order = [highlighted] * (highlighted in by_day) + [hotel for hotel in by_day if hotel != highlighted]
    tips = [
        _tip(f"Prix connus le {short_day(day)}", "", [
            (MINE if hotel == highlighted else OTHERS, hotel, euros(price))
            for hotel, price in by_day.loc[day].sort_values(ascending=False).items() if not pd.isna(price)
        ])
        for day in days
    ]
    series = []
    for hotel in order:
        mine = hotel == highlighted
        line = _line(hotel, by_day[hotel], MINE if mine else OTHERS, None if series else tips, z=4 if mine else 2)
        line["endLabel"] = {
            "show": True, "formatter": "{a}", "fontSize": 11, "color": MINE if mine else MUTED, "fontWeight": "bold" if mine else "normal",
        }
        line["labelLayout"] = {"moveOverlap": "shiftY"}
        if not mine:
            line["lineStyle"] |= {"width": 1.5, "opacity": 0.6}
        series.append(line)
    options = _options(days, series)
    options["grid"]["right"] = 84  # place des noms, au bout des lignes
    return options


def years(nights, hotel):
    """Prix de chaque nuit, face au même jour de la semaine un an plus tôt.

    `nights` : une ligne par nuit, colonnes current, event, before, night_before, event_before.
    """
    tips = [
        _tip(hotel, "", [
            (MINE, _with_event(short_day(day), night.event), euros(night.current)),
            (OTHERS, _with_event(short_day(night.night_before), night.event_before), euros(night.before)),
        ])
        for day, night in zip(nights.index, nights.itertuples())
    ]
    # Une nuit sans prix est enjambée : sinon, une nuit isolée entre deux trous ne se verrait pas.
    return _options(list(nights.index), [
        _line(hotel, nights["current"], MINE, tips, z=4) | {"connectNulls": True},
        _line("Un an plus tôt", nights["before"], OTHERS, z=3) | {"connectNulls": True},
    ])


def weekdays(table):
    """Prix moyen par jour de la semaine : colonnes groupées, un seul axe Y qui part de 0."""
    tips = [
        _tip(FULL_DAYS[day].capitalize(), "", [
            (MINE, "Mon prix", euros(row.price, 2)),
            (OTHERS, "Concurrents, médiane", euros(row.median)),
        ])
        for day, row in zip(table.index, table.itertuples())
    ]
    axis = {"axisLine": {"show": False}, "axisTick": {"show": False}}
    bar = {"type": "bar", "barMaxWidth": 20, "barGap": "10%"}
    return _base(
        axis | {
            "type": "category", "data": list(DAYS), "axisLine": {"lineStyle": {"color": GRID}},
            "axisLabel": {"color": MUTED},
        },
        axis | {
            "type": "value", "min": 0, "axisLabel": {"color": MUTED, "formatter": "{value} €"},
            "splitLine": {"lineStyle": {"color": GRID}},
        },
        [
            bar | {
                "name": "Mon prix", "data": _values(table["price"], tips),
                "itemStyle": {"color": MINE, "borderRadius": [4, 4, 0, 0]},
            },
            bar | {
                "name": "Concurrents, médiane", "data": _values(table["median"]),
                "itemStyle": {"color": OTHERS, "borderRadius": [4, 4, 0, 0]},
            },
        ],
        pointer={"type": "shadow"},
    )


def _with_event(text, event):
    return f"{text}, {event}" if event else text


def _base(x_axis, y_axis, series, pointer=None):
    return {
        "animation": False,
        "textStyle": {"fontFamily": FONT, "fontSize": 12},
        "grid": {"left": 4, "right": 8, "top": 12, "bottom": 4, "containLabel": True},
        "tooltip": {
            "trigger": "axis", "confine": True, "padding": [8, 12], "borderColor": GRID,
            "axisPointer": pointer or {"type": "line", "lineStyle": {"color": MUTED, "type": "solid", "width": 1}},
            "textStyle": {"color": TEXT, "fontSize": 13, "fontFamily": FONT},
            # Le texte, préparé et protégé en Python, voyage avec la première série.
            ":formatter": "items => items.find(item => item.data && item.data.tip)?.data.tip || ''",
        },
        "xAxis": x_axis,
        "yAxis": y_axis,
        "series": series,
    }


def _options(days, series):
    ticks = _ticks(days)
    axis = {"axisLine": {"show": False}, "axisTick": {"show": False}}
    return _base(
        axis | {
            "type": "category", "data": [day.strftime("%Y-%m-%d") for day in days], "axisLine": {"lineStyle": {"color": GRID}},
            "axisLabel": {
                "color": MUTED, "hideOverlap": True,
                ":interval": f"index => index in {json.dumps(ticks)}",
                ":formatter": f"(value, index) => ({json.dumps(ticks)})[index]",
            },
        },
        [
            axis | {"type": "value", "scale": True, "axisLabel": {"color": MUTED, "formatter": "{value} €"},
                    "splitLine": {"lineStyle": {"color": GRID}}},
            # Hauteur des bandes d'événement. Même masqué, un axe réserve la place de ses étiquettes.
            {"type": "value", "min": 0, "max": 1, "show": False, "axisLabel": {"show": False}},
        ],
        series,
    )


def _line(name, values, color, tips=None, z=2):
    return {
        "name": name, "type": "line", "data": _values(values, tips), "z": z,
        "showSymbol": len(values) == 1, "symbol": "circle", "symbolSize": 8,
        "lineStyle": {"color": color, "width": 2, "cap": "round", "join": "round"},
        "itemStyle": {"color": color, "borderColor": "#ffffff", "borderWidth": 2},
        "emphasis": {"lineStyle": {"width": 2}},
    }


def _values(values, tips=None):
    values = [None if pd.isna(value) else round(float(value), 2) for value in values]
    return values if tips is None else [{"value": value, "tip": tip} for value, tip in zip(values, tips)]


def _event_bands(events):
    """Fond coloré sur les nuits d'événement, le nom sur la première."""
    names = [name if name != before else "" for name, before in zip(events, ["", *events])]
    return {
        "type": "bar", "yAxisIndex": 1, "barWidth": "101%", "silent": True, "z": 0, "itemStyle": {"color": EVENT},
        "data": [
            {"value": 1 if event else None, "label": {"show": bool(name), "formatter": name[:28].replace("{", "(")}}
            for event, name in zip(events, names)
        ],
        "label": {"position": "insideTopLeft", "color": MUTED, "fontSize": 11},
        "labelLayout": {"hideOverlap": True},
    }


def _ticks(days):
    """{position: étiquette} : les samedis, ou le premier de chaque mois sur une longue période."""
    if len(days) <= 16:
        return {i: f"{day:%d/%m}" for i, day in enumerate(days)}
    if len(days) <= 100:
        return {i: f"{day:%d/%m}" for i, day in enumerate(days) if day.weekday() == 5}
    return {i: f"{MONTHS[day.month - 1]} {day:%y}" for i, day in enumerate(days) if day.day == 1}


def _tip(title, subtitle, lines):
    """Infobulle. Les noms saisis sont échappés."""
    rows = "".join(
        f'<div style="display:flex;gap:8px;align-items:center">'
        f'<span style="width:12px;border-top:2px solid {color or "transparent"}"></span>'
        f'<span style="color:{MUTED};flex:1;padding-right:16px">{escape(str(name))}</span>'
        f'<b style="font-variant-numeric:tabular-nums">{escape(value)}</b></div>'
        for color, name, value in lines
    )
    subtitle = f'<div style="color:{MUTED};margin-bottom:4px">{escape(subtitle)}</div>' if subtitle else ""
    return f'<div style="font-weight:600;margin-bottom:4px">{escape(title)}</div>{subtitle}{rows}'
