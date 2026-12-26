"""Journal de l'automate : écrit dans un fichier par l'automate, relu par l'interface."""
import re
from datetime import datetime

from loguru import logger

from .paths import data_dir

FORMAT = "{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}"
_ENTRY = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| (\w+) *\| \S+ - (.*)")
_READ_BYTES = 2_000_000  # plusieurs jours de journal

OUTCOME = re.compile(r"(\w+)\.\.\. (DONE|FAILED)")  # fin d'une tâche de scheduler.py


def write_to_file():
    """Garde 4 fichiers de 5 Mo au plus. Un dossier protégé est signalé sans arrêter l'automate."""
    try:
        logger.add(
            data_dir() / "automate.log", level="INFO", format=FORMAT, encoding="utf-8",
            rotation="5 MB", retention=3,
            diagnose=False,  # sinon une erreur WuBook écrit le mot de passe dans le fichier
        )
    except OSError as e:
        logger.warning(f"Journal non gardé dans {data_dir()}: {e}")


def read_entries():
    """Dernières entrées, de la plus ancienne à la plus récente : time, level, message, details."""
    if not data_dir().is_dir():
        return []
    files = sorted(data_dir().glob("automate*.log"), key=lambda path: path.stat().st_mtime)
    text = "".join(path.read_text(encoding="utf-8", errors="replace") for path in files[-2:])
    entries = []
    for line in text[-_READ_BYTES:].splitlines():
        match = _ENTRY.fullmatch(line)
        if match:
            time, level, message = match.groups()
            time = datetime.strptime(time, "%Y-%m-%d %H:%M:%S")
            entries.append({"time": time, "level": level, "message": message, "details": ""})
        elif entries:  # suite d'un message : la trace d'une erreur
            entries[-1]["details"] += line + "\n"
    return entries


def reason(entry):
    """Cause d'un échec : la dernière ligne de la trace, sans le module de l'erreur."""
    last_line = (entry["details"].strip() or entry["message"]).splitlines()[-1]
    return re.sub(r"^(\w+\.)+(?=\w+: )", "", last_line)


def job_states(entries):
    """Où en est chaque tâche passée dans le journal.

    {tâche: {"ok": dernier passage réussi, "done": dernière réussite, "failed": dernier échec, "reason": sa cause}}
    """
    states = {}
    for entry in entries:
        outcome = OUTCOME.match(entry["message"])
        if not outcome:
            continue
        state = states.setdefault(outcome[1], {})
        state["ok"] = outcome[2] == "DONE"
        if state["ok"]:
            state["done"] = entry["time"]
        else:
            state["failed"] = entry["time"]
            state["reason"] = reason(entry)
    return states
