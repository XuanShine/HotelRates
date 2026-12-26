"""Hôtels gérés, décrits dans clients.yml."""
import os

import yaml

from .paths import REPO_ROOT


def read_clients():
    """{nom: réglages}, dans l'ordre du fichier."""
    with open(os.path.join(REPO_ROOT, "clients.yml"), "r") as f_in:
        return yaml.safe_load(f_in)


def client_name(sheet_key):
    """Nom de l'hôtel d'un Google Sheet. À défaut, la clé du Sheet."""
    for name, data_client in read_clients().items():
        if data_client["key"] == sheet_key:
            return name
    return sheet_key
