"""Shim: web interface, same entry as `python -m hotelrates.ui.main`."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from hotelrates.ui.main import main

if __name__ == "__main__":
    main()
