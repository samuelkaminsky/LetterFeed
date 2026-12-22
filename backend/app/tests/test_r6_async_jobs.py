from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.core import newsletter_jobs
from app.core.newsletter_jobs import (
    _MAX_JOBS,
    NewsletterJobStatus,
    complete_newsletter_job,
    create_newsletter_job,
    fail_newsletter_job,
    get_latest_newsletter_job,
    get_newsletter_job,
    reset_newsletter_jobs,
    update_newsletter_job,
)


@pytest.fixture(autouse=True)
def _isolate_newsletter_jobs():
    """Keep process-local job registry isolated across tests."""
    reset_newsletter_jobs()
    yield
    reset_newsletter_jobs()


def test_create_job_defaults_and_immutability():
    """Creating a job initializes a frozen running snapshot with a 12-char hex ID."""
    backfill_job = create_newsletter_job("backfill", "nl-1")
    reprocess_job = create_newsletter_job("reprocess", "nl-2")

    assert len(backfill_job.job_id) == 12
    assert int(backfill_job.job_id, 16) >= 0
    assert backfill_job.job_id != reprocess_job.job_id

    assert backfill_job.kind == "backfill"
    assert backfill_job.newsletter_id == "nl-1"
    assert backfill_job.status == "running"
    assert backfill_job.checked == 0
    assert backfill_job.updated == 0
    assert backfill_job.ingested == 0
    assert backfill_job.skipped_existing == 0
    assert backfill_job.folders_scanned == []
    assert backfill_job.current_folder is None
    assert backfill_job.error is None
    assert backfill_job.started_at.tzinfo == UTC
    assert backfill_job.finished_at is None

    assert reprocess_job.kind == "reprocess"
    assert get_newsletter_job(backfill_job.job_id) == backfill_job

    with pytest.raises(ValidationError):
        backfill_job.checked = 99  # type: ignore[misc]


def test_job_lifecycle_running_update_complete():
    """Updating progress and completing a job preserves and finalizes state."""
    job = create_newsletter_job("backfill", "nl-1")
    caller_folders = ["INBOX"]

    progressed = update_newsletter_job(
        job.job_id,
        checked=5,
        ingested=3,
        skipped_existing=2,
        folders_scanned=caller_folders,
        current_folder="INBOX",
    )
    assert progressed is not None
    assert progressed.status == "running"
    assert progressed.checked == 5
    assert progressed.updated == 0
    assert progressed.ingested == 3
    assert progressed.skipped_existing == 2
    assert progressed.folders_scanned == ["INBOX"]
    assert progressed.current_folder == "INBOX"

    # Mutating caller's list must not mutate the stored snapshot.
    caller_folders.append("Archive")
    stored = get_newsletter_job(job.job_id)
    assert stored is not None
    assert stored.folders_scanned == ["INBOX"]

    # Partial updates preserve untouched fields and clamp negative values to 0.
    progressed_again = update_newsletter_job(
        job.job_id,
        checked=12,
        updated=-4,
        current_folder="Archive",
        folders_scanned=["INBOX", "Archive"],
    )
    assert progressed_again is not None
    assert progressed_again.checked == 12
    assert progressed_again.updated == 0
    assert progressed_again.ingested == 3
    assert progressed_again.skipped_existing == 2
    assert progressed_again.folders_scanned == ["INBOX", "Archive"]
    assert progressed_again.current_folder == "Archive"

    # No-op update with all None kwargs returns existing snapshot.
    assert update_newsletter_job(job.job_id) == progressed_again

    # Completing without folders_scanned retains folders accumulated during updates.
    completed = complete_newsletter_job(
        job.job_id,
        checked=15,
        updated=1,
        ingested=10,
        skipped_existing=4,
    )
    assert completed is not None
    assert completed.status == "completed"
    assert completed.checked == 15
    assert completed.updated == 1
    assert completed.ingested == 10
    assert completed.skipped_existing == 4
    assert completed.folders_scanned == ["INBOX", "Archive"]
    assert completed.current_folder is None
    assert completed.error is None
    assert completed.finished_at is not None
    assert completed.finished_at.tzinfo == UTC
    assert completed.finished_at >= completed.started_at

    # Late updates or fail calls do not overwrite a completed job.
    stale_update = update_newsletter_job(
        job.job_id, checked=999, current_folder="Trash"
    )
    assert stale_update == completed
    assert fail_newsletter_job(job.job_id, "late cleanup error") == completed
    assert get_newsletter_job(job.job_id) == completed


def test_complete_job_overrides_folders_and_clamps_negatives():
    """Completing a job with explicit folders_scanned replaces prior folders."""
    job = create_newsletter_job("reprocess", "nl-2")
    update_newsletter_job(job.job_id, folders_scanned=["INBOX"], current_folder="INBOX")

    explicit_folders = ["INBOX", "All Mail"]
    completed = complete_newsletter_job(
        job.job_id,
        checked=-5,
        updated=-2,
        ingested=-1,
        skipped_existing=-3,
        folders_scanned=explicit_folders,
    )
    assert completed is not None
    assert completed.checked == 0
    assert completed.updated == 0
    assert completed.ingested == 0
    assert completed.skipped_existing == 0
    assert completed.folders_scanned == ["INBOX", "All Mail"]

    explicit_folders.append("Mutated")
    stored = get_newsletter_job(job.job_id)
    assert stored is not None
    assert stored.folders_scanned == ["INBOX", "All Mail"]


def test_job_lifecycle_fail_and_error_truncation():
    """Failing a job records a 2000-char truncated error and preserves progress."""
    job = create_newsletter_job("reprocess", "nl-fail")
    update_newsletter_job(
        job.job_id,
        checked=7,
        updated=4,
        folders_scanned=["INBOX"],
        current_folder="Archive",
    )

    long_error = "E" * 2600
    failed = fail_newsletter_job(job.job_id, long_error)
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    assert len(failed.error) == 2000
    assert failed.error == "E" * 2000
    assert failed.checked == 7
    assert failed.updated == 4
    assert failed.folders_scanned == ["INBOX"]
    assert failed.current_folder is None
    assert failed.finished_at is not None
    assert failed.finished_at.tzinfo == UTC

    # Late updates or complete calls do not overwrite a failed job.
    assert update_newsletter_job(job.job_id, checked=100) == failed
    assert complete_newsletter_job(job.job_id, checked=100) == failed
    assert get_newsletter_job(job.job_id) == failed


def test_unknown_job_id_returns_none():
    """Operations against unknown job IDs safely return None."""
    assert get_newsletter_job("missing00000") is None
    assert update_newsletter_job("missing00000", checked=1) is None
    assert complete_newsletter_job("missing00000", checked=1) is None
    assert fail_newsletter_job("missing00000", "boom") is None


def test_lru_eviction_at_max_jobs():
    """Registry stays bounded at _MAX_JOBS and evicts the least recently used job."""
    assert _MAX_JOBS == 50

    jobs = [create_newsletter_job("backfill", f"nl-{idx}") for idx in range(_MAX_JOBS)]
    assert len(newsletter_jobs._jobs) == _MAX_JOBS
    assert len(newsletter_jobs._job_order) == _MAX_JOBS

    # Refresh job 0 via read and job 1 via progress update so job 2 becomes LRU.
    assert get_newsletter_job(jobs[0].job_id) is not None
    assert update_newsletter_job(jobs[1].job_id, checked=1) is not None

    overflow_job = create_newsletter_job("reprocess", "nl-overflow")
    assert len(newsletter_jobs._jobs) == _MAX_JOBS
    assert len(newsletter_jobs._job_order) == _MAX_JOBS

    # Jobs 0 and 1 survive; job 2 (LRU) is evicted; overflow job is present.
    assert get_newsletter_job(jobs[0].job_id) is not None
    assert get_newsletter_job(jobs[1].job_id) is not None
    assert get_newsletter_job(jobs[2].job_id) is None
    assert jobs[2].job_id not in newsletter_jobs._job_order
    assert get_newsletter_job(overflow_job.job_id) == overflow_job

    # Bulk overflow keeps size strictly capped at _MAX_JOBS.
    for idx in range(25):
        create_newsletter_job("backfill", f"nl-extra-{idx}")
    assert len(newsletter_jobs._jobs) == _MAX_JOBS
    assert len(newsletter_jobs._job_order) == _MAX_JOBS


def test_get_latest_newsletter_job_filters_by_newsletter_and_kind():
    """Latest-job lookup filters accurately and ignores LRU read reordering."""
    assert get_latest_newsletter_job("nl-a") is None

    a_backfill_1 = create_newsletter_job("backfill", "nl-a")
    b_backfill = create_newsletter_job("backfill", "nl-b")
    a_reprocess_1 = create_newsletter_job("reprocess", "nl-a")
    a_backfill_2 = create_newsletter_job("backfill", "nl-a")

    assert get_latest_newsletter_job("nl-a") == a_backfill_2
    assert get_latest_newsletter_job("nl-a", kind="backfill") == a_backfill_2
    assert get_latest_newsletter_job("nl-a", kind="reprocess") == a_reprocess_1
    assert get_latest_newsletter_job("nl-b") == b_backfill
    assert get_latest_newsletter_job("nl-b", kind="reprocess") is None

    # Reading an older job refreshes its LRU position but must not make it "latest".
    assert get_newsletter_job(a_backfill_1.job_id) == a_backfill_1
    assert get_latest_newsletter_job("nl-a") == a_backfill_2
    assert get_latest_newsletter_job("nl-a", kind="backfill") == a_backfill_2

    # Completing an older job also must not supersede a newer job in latest lookup.
    complete_newsletter_job(a_backfill_1.job_id, checked=10)
    assert get_latest_newsletter_job("nl-a", kind="backfill") == a_backfill_2


def test_utc_iso_json_serialization():
    """Serialize naive and offset datetimes as UTC ISO-8601 strings in JSON mode."""
    naive_start = datetime(2026, 12, 22, 15, 0, 0)
    offset_finish = datetime(
        2026, 12, 22, 10, 30, 0, tzinfo=timezone(timedelta(hours=-5))
    )

    running_status = NewsletterJobStatus(
        job_id="0123456789ab",
        kind="backfill",
        newsletter_id="nl-1",
        started_at=naive_start,
    )
    running_json = running_status.model_dump(mode="json")
    assert running_json["started_at"] == "2026-12-22T15:00:00+00:00"
    assert running_json["finished_at"] is None

    finished_status = NewsletterJobStatus(
        job_id="fedcba987654",
        kind="reprocess",
        newsletter_id="nl-1",
        status="completed",
        checked=4,
        updated=2,
        started_at=naive_start,
        finished_at=offset_finish,
    )
    finished_json = finished_status.model_dump(mode="json")
    assert finished_json["started_at"] == "2026-12-22T15:00:00+00:00"
    assert finished_json["finished_at"] == "2026-12-22T15:30:00+00:00"

    # Python mode retains datetime instances.
    python_dump = finished_status.model_dump(mode="python")
    assert isinstance(python_dump["started_at"], datetime)
    assert isinstance(python_dump["finished_at"], datetime)


def test_concurrent_job_operations_are_thread_safe():
    """Concurrent creates, updates, lookups, and completions maintain invariants."""
    total_workers = 16
    jobs_per_worker = 10

    def _run_worker(worker_idx: int) -> list[str]:
        created_ids: list[str] = []
        for step in range(jobs_per_worker):
            kind = "backfill" if (worker_idx + step) % 2 == 0 else "reprocess"
            newsletter_id = f"nl-{(worker_idx + step) % 6}"
            job = create_newsletter_job(kind, newsletter_id)
            created_ids.append(job.job_id)

            update_newsletter_job(
                job.job_id,
                checked=step + 1,
                ingested=step,
                folders_scanned=["INBOX"],
                current_folder="INBOX",
            )
            _ = get_newsletter_job(job.job_id)
            _ = get_latest_newsletter_job(newsletter_id)
            _ = get_latest_newsletter_job(newsletter_id, kind=kind)

            if step % 3 == 0:
                fail_newsletter_job(job.job_id, f"worker-{worker_idx}-error-{step}")
            else:
                complete_newsletter_job(
                    job.job_id,
                    checked=step + 1,
                    updated=1,
                    ingested=step,
                    folders_scanned=["INBOX", "Archive"],
                )
        return created_ids

    with ThreadPoolExecutor(max_workers=total_workers) as executor:
        results = list(executor.map(_run_worker, range(total_workers)))

    all_ids = [job_id for worker_ids in results for job_id in worker_ids]
    assert len(all_ids) == total_workers * jobs_per_worker
    assert len(set(all_ids)) == len(all_ids)

    assert len(newsletter_jobs._jobs) == _MAX_JOBS
    assert len(newsletter_jobs._job_order) == _MAX_JOBS

    for job in list(newsletter_jobs._jobs.values()):
        assert job.status in ("completed", "failed")
        assert job.finished_at is not None
        assert job.current_folder is None
        if job.status == "failed":
            assert job.error is not None
        else:
            assert job.error is None
