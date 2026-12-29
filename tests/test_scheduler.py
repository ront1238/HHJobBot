"""Тесты планировщика APScheduler: расписание, восстановление, отсутствие наложений."""

import threading
import time
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from engine.scheduler import JOB_ID, SchedulerService

TZ = timezone(timedelta(hours=3))
# Фиксированное «будущее» время, чтобы APScheduler не воспринимал задания как
# просроченные относительно реальных часов во время тестов.
NOW = datetime(2030, 1, 1, 10, 0, tzinfo=TZ)


def _scheduler_service(repo, settings_service, job=None, start_delay=5.0):
    calls = []

    def job_func():
        calls.append("called")

    service = SchedulerService(
        job or job_func,
        repo,
        settings_service,
        clock=lambda: NOW,
        scheduler=BackgroundScheduler(timezone="UTC"),
        start_delay_seconds=start_delay,
    )
    return service, calls


def test_compute_next_run_first_start(repo, settings_service):
    service, _ = _scheduler_service(repo, settings_service)
    next_run = service.compute_next_run(NOW)
    assert next_run == NOW + timedelta(seconds=5)


def test_compute_next_run_not_overdue(repo, settings_service):
    repo.set_setting("last_cycle_at", (NOW - timedelta(minutes=10)).isoformat())
    service, _ = _scheduler_service(repo, settings_service)
    next_run = service.compute_next_run(NOW)
    assert next_run == NOW + timedelta(minutes=20)  # last + 30 минут


def test_compute_next_run_overdue_recovers_soon(repo, settings_service):
    repo.set_setting("last_cycle_at", (NOW - timedelta(hours=2)).isoformat())
    service, _ = _scheduler_service(repo, settings_service)
    next_run = service.compute_next_run(NOW)
    assert next_run == NOW + timedelta(seconds=5)


def test_compute_next_run_exact_boundary_recovers(repo, settings_service):
    repo.set_setting("last_cycle_at", (NOW - timedelta(minutes=30)).isoformat())
    service, _ = _scheduler_service(repo, settings_service)
    assert service.compute_next_run(NOW) == NOW + timedelta(seconds=5)


def test_compute_next_run_uses_new_interval(repo, settings_service):
    repo.set_setting("last_cycle_at", (NOW - timedelta(minutes=10)).isoformat())
    settings_service.set_interval(60)
    service, _ = _scheduler_service(repo, settings_service)
    assert service.compute_next_run(NOW) == NOW + timedelta(minutes=50)


def test_start_registers_single_job_and_shutdown_cleans_up(repo, settings_service):
    service, calls = _scheduler_service(repo, settings_service, start_delay=3600)
    assert service.running is False
    assert service.next_run_time() is None

    service.start()
    assert service.running is True
    job = service.scheduler.get_job(JOB_ID)
    assert job is not None
    assert job.id == JOB_ID
    assert job.max_instances == 1
    assert job.coalesce is True
    # Первый запуск запланирован на NOW + 3600 сек (в будущем, задания не выполняются).
    expected_ts = (NOW + timedelta(seconds=3600)).timestamp()
    assert job.next_run_time.timestamp() == expected_ts
    assert service.next_run_time().timestamp() == expected_ts
    assert calls == []

    service.start()  # повторный вызов безопасен
    assert len(service.scheduler.get_jobs()) == 1

    service.shutdown()
    assert service.running is False


def test_start_uses_last_cycle_for_recovery(repo, settings_service):
    repo.set_setting("last_cycle_at", (NOW - timedelta(minutes=10)).isoformat())
    service, _ = _scheduler_service(repo, settings_service, start_delay=3600)
    service.start()
    try:
        job = service.scheduler.get_job(JOB_ID)
        expected_ts = (NOW + timedelta(minutes=20)).timestamp()
        assert job.next_run_time.timestamp() == expected_ts
        # Проверяем интервал триггера (30 минут).
        assert job.trigger.interval == timedelta(minutes=30)
    finally:
        service.shutdown()


def test_reschedule_after_interval_change(repo, settings_service):
    service, _ = _scheduler_service(repo, settings_service, start_delay=3600)
    service.start()
    try:
        settings_service.set_interval(15)
        next_run = service.reschedule()
        assert next_run == NOW + timedelta(seconds=3600)  # last_cycle_at отсутствует
        job = service.scheduler.get_job(JOB_ID)
        assert job.trigger.interval == timedelta(minutes=15)
        assert len(service.scheduler.get_jobs()) == 1
    finally:
        service.shutdown()


def test_reschedule_before_start_does_not_fail(repo, settings_service):
    service, _ = _scheduler_service(repo, settings_service)
    settings_service.set_interval(45)
    next_run = service.reschedule()
    assert next_run == NOW + timedelta(seconds=5)
    assert service.running is False


def test_trigger_now_runs_job_in_background_thread(repo, settings_service):
    event = threading.Event()
    thread_names = []

    def job_func():
        thread_names.append(threading.current_thread().name)
        event.set()

    service, _ = _scheduler_service(repo, settings_service, job=job_func)
    assert service.trigger_now() is True
    assert event.wait(timeout=3), "фоновая задача не выполнилась"
    assert thread_names == ["hh-jobbot-manual-cycle"]


def test_trigger_now_prefers_manual_job_func(repo, settings_service):
    event = threading.Event()
    called = []

    def scheduled_job():
        called.append("scheduled")

    def manual_job():
        called.append("manual")
        event.set()

    service = SchedulerService(
        scheduled_job,
        repo,
        settings_service,
        clock=lambda: NOW,
        scheduler=BackgroundScheduler(timezone="UTC"),
        manual_job_func=manual_job,
    )
    assert service.trigger_now() is True
    assert event.wait(timeout=3)
    assert called == ["manual"]


def test_background_job_exceptions_are_swallowed(repo, settings_service, caplog):
    called = threading.Event()

    def failing_job():
        called.set()
        raise RuntimeError("boom")

    service, _ = _scheduler_service(repo, settings_service, job=failing_job)
    service.trigger_now()
    assert called.wait(timeout=3)
    for _ in range(100):
        if "Необработанная ошибка фонового задания поиска" in caplog.text:
            break
        time.sleep(0.02)
    assert "Необработанная ошибка фонового задания поиска" in caplog.text
