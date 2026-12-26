# %%
import yaml
import pandas as pd
import numpy as np
import gspread
from random import choice
from gspread_dataframe import get_as_dataframe, set_with_dataframe
from .adapters import sheets as ss
from datetime import date
pd.set_option('future.no_silent_downcasting', True)
import os
# Get the folder where this script is located
base_dir = os.path.dirname(os.path.abspath(__file__))

def load_config(sheet_key):
    WORKSHEET = ss.open_worksheet(sheet_key, "config")
    df = get_as_dataframe(WORKSHEET, index_col=0, skip_blank_lines=True, evaluate_formulas=True, dtype={'value': object})
    # config['value'] = config["value"].astype('object')
    return df

def request_update(sheet_key):
    """Coche update_go : l'automate relit cette case toutes les 2 minutes et met tout à jour."""
    WORKSHEET = ss.open_worksheet(sheet_key, "config")
    header, *lines = WORKSHEET.get_all_values()
    row = [line[0] for line in lines].index("update_go") + 2
    WORKSHEET.update_cell(row, header.index("value") + 1, True)

def reset_update_go(config):
    config.loc["update_go", "value"] = False

def export_config(sheet_key, df):
    WORKSHEET = ss.open_worksheet(sheet_key, "config")
    set_with_dataframe(
        WORKSHEET,
        df,
        include_index=True
    )


if __name__ == "__main__":
    sheet_key = "10vet57RQGSTB2SLOLhwJPehER9nU6gixURsYHv6NULU"
    config = load_config(sheet_key)
    if config.loc["update_go", "value"]:
        reset_update_go(config)
        export_config(sheet_key, config)
