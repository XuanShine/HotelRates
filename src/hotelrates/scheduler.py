import datetime
import functools
import os
import sys
import threading
import time

import schedule
import yaml

from . import veille_competitive
from . import internetPrice
from . import dispo
from . import price
from . import config
from .adapters import sheets
from .paths import REPO_ROOT

from loguru import logger
C = os.path.abspath(os.path.dirname(__file__))

# Configuration du fichier de log
# logger.add(
#     os.path.join(C, "logs", "hotelrates.log"),  # Chemin du fichier
#     rotation="10 MB",          # Nouveau fichier quand il atteint 10 Mo
#     retention="10 days",       # Supprime les logs vieux de plus de 10 jours
#     level="INFO"               # Ne note pas les "DEBUG", seulement INFO et plus grave
# )

# logger.add(
#     os.path.join(C, "logs", "hotelrates.log"),  # Chemin du fichier
#     rotation="10 MB",          # Nouveau fichier quand il atteint 10 Mo
#     retention="10 days",       # Supprime les logs vieux de plus de 10 jours
#     level="DEBUG"               # Ne note pas les "DEBUG", seulement INFO et plus grave
# )
# Pour Docker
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
        diagnose=False  # Sinon une erreur WuBook affiche le mot de passe et la clé dans les logs
    )


# Une page web figée peut bloquer une tâche sans fin, et toutes les autres avec elle.
# Au-delà de ce délai, le processus s'arrête et Docker le relance (restart: unless-stopped).
MAX_JOB_SECONDS = float(os.getenv("MAX_JOB_SECONDS", "3600"))


def _stop_stuck_process(name):
    logger.critical(f"{name} stuck for {MAX_JOB_SECONDS:g} s: stopping the process")
    logger.complete()
    os._exit(1)


# --- The Parallel Wrapper ---
def run_threaded(job_func):
    job_thread = threading.Thread(target=job_func)
    job_thread.start()

# Decorator to catch errors
# On va utiliser logger.catch
# def catch_exceptions(job_func):
#     @functools.wraps(job_func)
#     def wrapper(*args, **kwargs):
#         try:
#             return job_func(*args, **kwargs)
#         except Exception as e:
#             import traceback
#             logger.error(f"Error in {job_func.__name__}: {e}")
#             traceback.print_exc() # Uncomment to see full error details
#     return wrapper


@logger.catch
def schedule_fill_one_missing_price_random(sheet_key):
    logger.info(f"fill_one_missing_price_random... (key:{sheet_key})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.fill_one_missing_price(df, trip_key, random=True)
    sheets.export_values(sheet_key, prices)
    logger.info("fill_one_missing_price_random... DONE")
    
@logger.catch
def schedule_fill_one_missing_price(sheet_key):
    logger.info(f"fill_one_missing_price... (key:{sheet_key})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.fill_one_missing_price(df, trip_key, random=False)
    sheets.export_values(sheet_key, prices)
    logger.info("fill_one_missing_price... DONE")

@logger.catch
def schedule_find_price_today(sheet_key):
    logger.info(f"find_price_today... (key: {sheet_key})")
    _, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    sheets.export_values(sheet_key, veille_competitive.find_price(trip_key))
    logger.info("find_price_today... DONE")

@logger.catch
def schedule_update_random_price(sheet_key, days):
    logger.info(f"update_random_price... (key:{sheet_key}, days:{days})")
    df, trip_key = veille_competitive.load_df_and_concurrents(sheet_key)
    prices = veille_competitive.update_random_price(df, trip_key, days)
    sheets.export_values(sheet_key, prices)
    logger.info("update_random_price... DONE")


@logger.catch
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
    logger.info("yield_revenue... DONE")


# Sans @logger.catch, comme upload_price : un échec doit arrêter yield_revenue.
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
    
@logger.catch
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
            
        config.reset_update_go(config_data)
        config.export_config(sheet_key, config_data)
        logger.info("UPDATE_GO... DONE")

@logger.catch
def cleanup(sheet_key):
    # TODO: rajouter des dates
    logger.info(f"cleanup... (key: {sheet_key})")
    removed = sheets.remove_past_rows(sheet_key)
    logger.info(f"cleanup... DONE ({removed} past night(s) removed)")




def load_clients():
    YAML_CLIENTS = os.path.join(REPO_ROOT, 'clients.yml')
    with open(YAML_CLIENTS, "r") as f_in:
        CLIENTS = yaml.safe_load(f_in)
    for name, data_client in CLIENTS.items():
        if data_client.get("veille"):
            schedule.every(7).to(13).minutes.do(schedule_fill_one_missing_price_random, data_client["key"])
            schedule.every().day.at("01:10").do(schedule_find_price_today, data_client["key"])
            schedule.every(10).minutes.do(
                schedule_update_random_price,
                data_client["key"],
                data_client.get("days", 30),
            )
        if data_client.get("calcul") and data_client.get("channelManager") and data_client.get("dispo"):
            schedule.every(10).minutes.do(yield_revenue, data_client["key"])

        schedule.every(2).minutes.do(watch_config, data_client["key"], data_client)
        schedule.every().day.at("00:05").do(cleanup, data_client["key"])


def run_due_jobs():
    """Run every due job. One failure is logged and rescheduled; the rest still run."""
    due = [job for job in schedule.jobs if job.should_run]
    for job in sorted(due):
        name = getattr(job.job_func, "__name__", repr(job.job_func))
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