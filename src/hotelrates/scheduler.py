import datetime
import os
import sys
import threading
import time

import schedule

from . import veille_competitive
from . import internetPrice
from . import dispo
from . import price
from . import config
from . import history
from . import journal
from .adapters import sheets
from .clients import read_clients
from .database import fill_database, read_settings

from loguru import logger


def setup_logging():
    # 1. On supprime le handler par défaut (qui écrit sur stderr avec un format générique)
    logger.remove()

    # 2. On récupère le niveau de log via une variable d'environnement (défaut: INFO)
    log_level = os.getenv("LOG_LEVEL", "INFO").upper()

    # 3. On ajoute un handler propre sur la sortie standard (STDOUT)
    logger.add(
        sys.stdout,
        level=log_level,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        colorize=True,
        enqueue=True,  # Important pour Docker : gère les logs de manière asynchrone (thread-safe)
        diagnose=False  # Sinon une erreur WuBook affiche le jeton dans les logs
    )

    # 4. Le même journal dans un fichier, pour l'interface
    journal.write_to_file()


# Une page web figée peut bloquer une tâche sans fin, et toutes les autres avec elle.
# Au-delà de ce délai, le processus s'arrête et Docker le relance (restart: unless-stopped).
MAX_JOB_SECONDS = float(os.getenv("MAX_JOB_SECONDS", "3600"))


def _stop_stuck_process(name):
    logger.critical(f"{name}... FAILED: stuck for {MAX_JOB_SECONDS:g} s, stopping the process")
    logger.complete()
    os._exit(1)


# --- The Parallel Wrapper ---
def run_threaded(job_func):
    job_thread = threading.Thread(target=job_func)
    job_thread.start()

def _job_name(job_func):
    """Nom d'une tâche dans le journal : « nom... », puis « nom... DONE » ou « nom... FAILED »."""
    return getattr(job_func, "__name__", repr(job_func)).removeprefix("schedule_")


# Decorator to catch errors
def catch_exceptions(job_func):
    """Une erreur est notée dans le journal sans arrêter les autres tâches."""
    return logger.catch(message=f"{_job_name(job_func)}... FAILED")(job_func)


@catch_exceptions
def start_history(sheet_key, copies=None):
    """Reprend dans l'historique le Sheet, puis ses anciennes copies : {onglet: jour de la copie}."""
    logger.info(f"start_history... (key: {sheet_key})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    saved = history.save_sheet_prices(df, trip_key)
    logger.info(f"{saved} price(s) taken from the Sheet")
    for tab, day in (copies or {}).items():
        if not history.has_copy(day):
            saved = history.save_copy(sheets.load_df(sheet_key, tab), trip_key, day)
            logger.info(f"{saved} row(s) taken from {tab}, copied on {day}")
    logger.info("start_history... DONE")

@catch_exceptions
def schedule_fill_one_missing_price_random(sheet_key):
    logger.info(f"fill_one_missing_price_random... (key:{sheet_key})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.fill_one_missing_price(df, trip_key, random=True)
    sheets.export_values(sheet_key, prices)
    logger.info("fill_one_missing_price_random... DONE")
    
@catch_exceptions
def schedule_fill_one_missing_price(sheet_key):
    logger.info(f"fill_one_missing_price... (key:{sheet_key})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.fill_one_missing_price(df, trip_key, random=False)
    sheets.export_values(sheet_key, prices)
    logger.info("fill_one_missing_price... DONE")

@catch_exceptions
def schedule_find_price_today(sheet_key):
    logger.info(f"find_price_today... (key: {sheet_key})")
    _, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    sheets.export_values(sheet_key, veille_competitive.find_price(trip_key))
    logger.info("find_price_today... DONE")

@catch_exceptions
def schedule_update_random_price(sheet_key, days):
    logger.info(f"update_random_price... (key:{sheet_key}, days:{days})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.update_random_price(df, trip_key, days)
    sheets.export_values(sheet_key, prices)
    logger.info("update_random_price... DONE")


@catch_exceptions
def schedule_update_prices_by_adults(days):
    logger.info(f"update_prices_by_adults... (days:{days})")
    night, count = veille_competitive.update_prices_by_adults(days)
    logger.info(f"{count} reading(s) saved for {night:%Y-%m-%d}")
    logger.info("update_prices_by_adults... DONE")


@catch_exceptions
def schedule_read_my_prices(days):
    logger.info(f"read_my_prices... (days:{days})")
    count = history.save_read_prices(internetPrice.read_my_prices(days))
    logger.info(f"{count} price change(s) read from WuBook")
    logger.info("read_my_prices... DONE")


@catch_exceptions
def yield_revenue(sheet_key):
    # TODO
    logger.info(f"yield_revenue... (key: {sheet_key})")
    # Ajout des dispo
    get_disponibilite(sheet_key)
    
    # Calcul du prix
    df = sheets.load_df(sheet_key)
    price.calcul_price_df(df)
    price.export_price(sheet_key, df)
    
    # Mise à jour des prix sur ChannelManager
    upload_price(sheet_key)
    history.save_my_prices(df)
    logger.info("yield_revenue... DONE")


# Sans @catch_exceptions, comme upload_price : un échec doit arrêter yield_revenue.
def get_disponibilite(sheet_key):
    # TODO
    logger.info(f"get_disponibilite... (key: {sheet_key})")
    df = sheets.load_df(sheet_key)
    df_dispo = dispo.get_df_dispo()
    df = dispo.add_dispo_to_df(df, df_dispo)
    dispo.export_dispo(sheet_key, df)
    logger.info("get_disponibilite... DONE")


def upload_price(sheet_key):
    # TODO
    logger.info(f"upload_price... (key: {sheet_key})")
    df = sheets.load_df(sheet_key, "Feuille2")
    internetPrice.upload_prices_df(df)
    logger.info("upload_price... DONE")
    
@catch_exceptions
def watch_config(sheet_key, data_client):
    try:
        config_data = config.load_config(sheet_key)
    except sheets.UNREACHABLE as e:
        logger.debug(f"Sheets unreachable while loading config for key {sheet_key}: {e}")
        logger.info("Sheets unreachable in watch_config, skipping this run...")
        return
    if config_data.loc["update_go", "value"]:
        logger.info(f"UPDATE_GO... (key: {sheet_key})")
        
        if data_client.get("veille"):
            schedule_find_price_today(sheet_key)
        if data_client.get("calcul") and data_client.get("channelManager") and data_client.get("dispo"):    
            yield_revenue(sheet_key)
            schedule_read_my_prices(read_settings().jours_suivis)
            
        config.reset_update_go(config_data)
        config.export_config(sheet_key, config_data)
        logger.info("UPDATE_GO... DONE")

@catch_exceptions
def cleanup(sheet_key):
    # TODO: rajouter des dates
    logger.info(f"cleanup... (key: {sheet_key})")
    removed = sheets.remove_past_rows(sheet_key)
    logger.info(f"cleanup... DONE ({removed} past night(s) removed)")




# Tâches dont la fréquence se choisit dans l'interface, page Autres paramètres.
ADJUSTABLE = "adjustable"
_applied_settings = None


@catch_exceptions
def watch_settings():
    """Reprogramme les tâches si leurs réglages ont changé dans l'interface."""
    global _applied_settings
    settings = read_settings()
    if settings.model_dump() == _applied_settings:
        return
    schedule.clear(ADJUSTABLE)
    clients = read_clients()
    for data_client in clients.values():
        key = data_client["key"]
        if data_client.get("veille"):
            shortest, longest = (max(1, round(settings.minutes_prix_manquant * ratio)) for ratio in (0.7, 1.3))
            schedule.every(shortest).to(longest).minutes.do(schedule_fill_one_missing_price_random, key).tag(ADJUSTABLE)
            schedule.every().day.at(settings.heure_ce_soir).do(schedule_find_price_today, key).tag(ADJUSTABLE)
            schedule.every(settings.minutes_releve).minutes.do(
                schedule_update_random_price, key, settings.jours_suivis
            ).tag(ADJUSTABLE)
        if data_client.get("calcul") and data_client.get("channelManager") and data_client.get("dispo"):
            schedule.every(settings.minutes_calcul).minutes.do(yield_revenue, key).tag(ADJUSTABLE)
    if any(data_client.get("channelManager") for data_client in clients.values()):
        schedule.every(settings.minutes_calcul).minutes.do(
            schedule_read_my_prices, settings.jours_suivis
        ).tag(ADJUSTABLE)
    if any(data_client.get("veille") for data_client in clients.values()):
        schedule.every(settings.minutes_adultes).minutes.do(
            schedule_update_prices_by_adults, settings.jours_suivis
        ).tag(ADJUSTABLE)
    _applied_settings = settings.model_dump()
    logger.info(f"Settings applied: {settings.model_dump_json(exclude={'id'})}")


def load_clients():
    fill_database()
    for data_client in read_clients().values():
        if data_client.get("veille"):
            start_history(data_client["key"], data_client.get("copies"))
        schedule.every(2).minutes.do(watch_config, data_client["key"], data_client)
        schedule.every().day.at("00:05").do(cleanup, data_client["key"])
    watch_settings()
    schedule.every(1).minutes.do(watch_settings)


def run_due_jobs():
    """Run every due job. One failure is logged and rescheduled; the rest still run."""
    due = [job for job in schedule.jobs if job.should_run]
    for job in sorted(due):
        name = _job_name(job.job_func)
        alarm = threading.Timer(MAX_JOB_SECONDS, _stop_stuck_process, [name])
        alarm.daemon = True
        alarm.start()
        try:
            ret = job.run()
        except Exception:
            logger.exception(
                f"Scheduler job failed ({name}); continuing with the next cycle"
            )
            job.last_run = datetime.datetime.now()
            try:
                job._schedule_next_run()
            except Exception:
                logger.exception(f"Could not reschedule job {name} after failure")
            continue
        finally:
            alarm.cancel()
        if isinstance(ret, schedule.CancelJob) or ret is schedule.CancelJob:
            schedule.cancel_job(job)


def main():
    setup_logging()
    logger.info("Before Scheduler")
    sheets.get_client()  # des identifiants Google absents ou invalides arrêtent tout de suite
    load_clients()
    logger.info("Scheduler started...")
    while True:
        # Network calls are bounded (WuBook XML-RPC, Google Sheets), and a
        # failed job must not stop the jobs that are also due.
        run_due_jobs()
        # Wait 1 second to avoid using 100% CPU
        time.sleep(1)
    
if __name__ == "__main__":

    main()