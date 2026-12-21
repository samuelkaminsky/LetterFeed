"""Scheduler for background tasks like email processing."""

from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from app.core.database import SessionLocal
from app.core.logging import get_logger
from app.crud.settings import get_settings
from app.services.email_processor import ProcessingInProgressError, process_emails

logger = get_logger(__name__)

INITIAL_CHECK_DELAY_SECONDS = 15


def job() -> None:
    """Process emails as a scheduled job."""
    logger.info("Scheduler job starting: process_emails")
    db = SessionLocal()
    try:
        process_emails(db)
        logger.info("Scheduler job finished: process_emails")
    except ProcessingInProgressError:
        logger.info("Scheduler job skipped: process_emails is already running")
    except Exception as e:
        logger.error(f"Error in scheduled job process_emails: {e}", exc_info=True)
    finally:
        db.close()


scheduler = BackgroundScheduler()


def start_scheduler_with_interval() -> None:
    """Start the scheduler with an interval based on application settings."""
    logger.info("Attempting to start scheduler...")
    db = SessionLocal()
    try:
        settings = get_settings(db)
        interval = settings.email_check_interval if settings else 15
        # Guard against a bad persisted value: minutes<=0 makes APScheduler raise
        # and would leave the job (and email processing) unscheduled.
        interval = max(1, interval)
        logger.info(f"Setting scheduler interval to {interval} minutes")
        scheduler.add_job(
            job,
            "interval",
            minutes=interval,
            id="email_check_job",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        if not scheduler.running:
            scheduler.add_job(
                job,
                "date",
                run_date=datetime.now(UTC)
                + timedelta(seconds=INITIAL_CHECK_DELAY_SECONDS),
                id="initial_email_check",
                replace_existing=True,
                misfire_grace_time=60,
            )
            scheduler.start()
            logger.info("Scheduler started.")
        else:
            logger.info("Scheduler is already running.")
    except Exception as e:
        logger.error(f"Failed to start scheduler: {e}", exc_info=True)
    finally:
        db.close()


def reschedule_email_job(interval_minutes: int) -> None:
    """Update the running email-check job's interval after a settings change."""
    if not scheduler.running:
        logger.info("Scheduler not running; new interval will apply on next startup.")
        return
    interval_minutes = max(1, interval_minutes)
    try:
        scheduler.reschedule_job(
            "email_check_job", trigger="interval", minutes=interval_minutes
        )
        logger.info(f"Rescheduled email check job to every {interval_minutes} minutes.")
    except Exception as e:
        logger.error(f"Failed to reschedule email check job: {e}", exc_info=True)


def get_next_run_time() -> datetime | None:
    """Return the next scheduled run time for email processing, if running."""
    if not scheduler.running:
        return None
    scheduled_job = scheduler.get_job("email_check_job")
    if scheduled_job is None:
        return None
    next_run = scheduled_job.next_run_time
    return next_run if isinstance(next_run, datetime) else None
