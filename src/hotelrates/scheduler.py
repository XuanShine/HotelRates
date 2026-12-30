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
from . import price_v2
from . import pms
from . import history
from . import journal
from . import nights
from .database import fill_database, read_settings, take_requests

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
def fill_missing_price():
    logger.info("fill_missing_price...")
    veille_competitive.fill_missing_price()
    logger.info("fill_missing_price... DONE")


@catch_exceptions
def update_oldest_price(days):
    logger.info(f"update_oldest_price... (days:{days})")
    veille_competitive.update_oldest_price(days)
    logger.info("update_oldest_price... DONE")


@catch_exceptions
def find_price_today():
    logger.info("find_price_today...")
    count = veille_competitive.find_price()
    logger.info(f"{count} reading(s) saved")
    logger.info("find_price_today... DONE")


@catch_exceptions
def update_prices_by_adults(days):
    logger.info(f"update_prices_by_adults... (days:{days})")
    night, count = veille_competitive.update_prices_by_adults(days)
    logger.info(f"{count} reading(s) saved for {night:%Y-%m-%d}")
    logger.info("update_prices_by_adults... DONE")


@catch_exceptions
def read_my_prices(days):
    logger.info(f"read_my_prices... (days:{days})")
    count = history.save_read_prices(internetPrice.read_my_prices(days))
    logger.info(f"{count} price change(s) read from WuBook")
    logger.info("read_my_prices... DONE")


@catch_exceptions
def yield_revenue():
    logger.info("yield_revenue...")
    # Toute erreur avant l'envoi arrête le cycle.
    loaded = nights.load_nights(dispo.free_rooms(), nights.read_closed_rooms())
    releves = history.public_prices(loaded.index[0], loaded.index[-1], adults=2)
    computed = price.calcul_prix(loaded, price.prix_concurrents(releves, loaded.index))
    internetPrice.send_prices(computed["prix"])
    history.save_my_nights(computed)
    logger.info("yield_revenue... DONE")


@catch_exceptions
def try_price_v2():
    if not pms.configured():
        return
    logger.info("try_price_v2...")
    stays = pms.update_stays()
    saved = history.save_trial(price_v2.compute_trial())
    logger.info(f"{stays} stay(s) read, {saved} trial night(s) saved")
    logger.info("try_price_v2... DONE")


@catch_exceptions
def watch_requests():
    """Si une mise à jour a été demandée, relève ce soir, recalcule et relit WuBook."""
    if not take_requests():
        return
    logger.info("UPDATE_GO...")
    find_price_today()
    yield_revenue()
    read_my_prices(read_settings().jours_suivis)
    logger.info("UPDATE_GO... DONE")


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
    shortest, longest = (max(1, round(settings.minutes_prix_manquant * ratio)) for ratio in (0.7, 1.3))
    schedule.every(shortest).to(longest).minutes.do(fill_missing_price).tag(ADJUSTABLE)
    schedule.every().day.at(settings.heure_ce_soir).do(find_price_today).tag(ADJUSTABLE)
    schedule.every(settings.minutes_releve).minutes.do(
        update_oldest_price, settings.jours_suivis
    ).tag(ADJUSTABLE)
    schedule.every(settings.minutes_calcul).minutes.do(yield_revenue).tag(ADJUSTABLE)
    schedule.every(settings.minutes_calcul).minutes.do(
        read_my_prices, settings.jours_suivis
    ).tag(ADJUSTABLE)
    schedule.every(settings.minutes_adultes).minutes.do(
        update_prices_by_adults, settings.jours_suivis
    ).tag(ADJUSTABLE)
    _applied_settings = settings.model_dump()
    logger.info(f"Settings applied: {settings.model_dump_json(exclude={'id'})}")


def plan_jobs():
    fill_database()
    schedule.every(10).seconds.do(watch_requests)
    watch_settings()
    schedule.every(1).minutes.do(watch_settings)
    schedule.every(60).minutes.do(try_price_v2)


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
    plan_jobs()
    logger.info("Scheduler started...")
    while True:
        # Network calls are bounded (WuBook XML-RPC), and a
        # failed job must not stop the jobs that are also due.
        run_due_jobs()
        # Wait 1 second to avoid using 100% CPU
        time.sleep(1)

if __name__ == "__main__":

    main()
