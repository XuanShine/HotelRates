from datetime import date, timedelta

import pandas as pd

from .adapters.sheets import export_values, load_df
from .wubook_api import get_avail, REAL_ROOMS


def export_dispo(sheet_key, df):
    export_values(sheet_key, df[["Libre"]])


def get_df_dispo():
    """index: pd.date
    Colonne: "Total"
    """
    today = date.today()
    years2 = date.today() + timedelta(days=729)
    disponibilite_brut = get_avail(today.strftime("%d/%m/%Y"), years2.strftime("%d/%m/%Y"))
    # exclure/filtrer les entrées vides avant de construire le DataFrame,
    # ou s’assurer que chaque valeur est une Series non vide
    # (ou fournir explicitement les dtypes).
    if isinstance(disponibilite_brut, dict):
        disponibilite_brut = {
            k: v for k, v in disponibilite_brut.items()
            if v is not None and not (hasattr(v, "__len__") and len(v) == 0)
        }
    df_dispo = pd.DataFrame(disponibilite_brut).T
    df_dispo.index = pd.to_datetime(df_dispo.index, dayfirst=True)
    df_dispo["Total"] = df_dispo[list(REAL_ROOMS)].sum(axis=1)
    return df_dispo

def add_dispo_to_df(df, df_dispo, df_entete="Libre", df_dispo_entete="Total"):
    df[df_entete] = df_dispo[df_dispo_entete].combine_first(df[df_entete])
    return df

if __name__ == "__main__":
    sheet_key = "10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU"
    df = load_df(sheet_key)
    df = add_dispo_to_df(df, get_df_dispo())
    export_dispo(sheet_key, df)

