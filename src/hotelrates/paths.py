import os
from pathlib import Path

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(PACKAGE_DIR, "..", ".."))


def data_dir():
    """Dossier de l'historique et du journal, à sauvegarder. DATA_DIR le déplace."""
    return Path(os.getenv("DATA_DIR") or os.path.join(REPO_ROOT, "data"))


def db_path():
    """Base SQLite : historique des prix, hôtels et réglages."""
    return data_dir() / "hotelrates.db"
