"""Pahalı hesaplar tek-uçuş: eşzamanlı istekler aynı hesabı bir kez koşturur (bellek taşması)."""
import threading
import uuid
from types import SimpleNamespace

import pytest

from app.profile import active_service
from app.recommend import diverse, service
from tests.test_queue_cpu_cache import RCFG, _graph, _row

THREADS = 4
WAIT = 5  # yalnız hata durumunda dolar; başarılı koşuda hiçbir bekleme süreye bağlı değil


class ArrivalLock:
    """Gerçek kilit; THREADS iş parçacığı kilide başvurunca `all_arrived` işaretlenir."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count_lock = threading.Lock()
        self._count = 0
        self.all_arrived = threading.Event()

    def __enter__(self):
        with self._count_lock:
            self._count += 1
            if self._count == THREADS:
                self.all_arrived.set()
        self._lock.acquire()

    def __exit__(self, *exc):
        self._lock.release()


def _run_concurrently(fn):
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(fn()), daemon=True) for _ in range(THREADS)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 2)
    assert len(results) == THREADS
    return results


@pytest.fixture
def clean_scores():
    active_service.clear_score_cache()
    yield
    active_service.clear_score_cache()


def test_concurrent_cached_scores_compute_once(monkeypatch, clean_scores):
    lock, calls = ArrivalLock(), []

    def slow(gm, body, cfg):
        calls.append(1)
        lock.all_arrived.wait(WAIT)  # diğerleri kilide gelene dek hesap sürer
        return {10: 0.5}

    monkeypatch.setattr(active_service, "_compute_lock", lock, raising=False)
    monkeypatch.setattr(active_service, "artist_scores", slow)
    gm, row = _graph(), _row(uuid.uuid4(), 1, [(1, 0.7)])
    results = _run_concurrently(lambda: active_service._cached_scores(gm, row, RCFG))
    assert len(calls) == 1
    assert results == [([0.5], {10: 0.5})] * THREADS


def test_score_cache_hit_does_not_wait_for_running_computation(monkeypatch, clean_scores):
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    gm = _graph()
    warm, cold = _row(uuid.uuid4(), 1, [(1, 0.7)]), _row(uuid.uuid4(), 1, [(2, 0.7)])
    active_service._cached_scores(gm, warm, RCFG)

    def blocked(gm, body, cfg):
        started.set()
        release.wait(WAIT)
        return {}

    monkeypatch.setattr(active_service, "artist_scores", blocked)
    slow = threading.Thread(
        target=active_service._cached_scores, args=(gm, cold, RCFG), daemon=True
    )
    slow.start()
    assert started.wait(WAIT)

    def hit():
        active_service._cached_scores(gm, warm, RCFG)
        done.set()

    threading.Thread(target=hit, daemon=True).start()
    try:
        assert done.wait(WAIT / 2)
    finally:
        release.set()
        slow.join(WAIT)


def test_failed_score_computation_releases_lock(monkeypatch, clean_scores):
    gm, row = _graph(), _row(uuid.uuid4(), 1, [(1, 0.7)])

    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(active_service, "artist_scores", boom)
    with pytest.raises(RuntimeError):
        active_service._cached_scores(gm, row, RCFG)
    monkeypatch.setattr(active_service, "artist_scores", lambda *a: {10: 0.5})
    assert active_service._cached_scores(gm, row, RCFG)[1] == {10: 0.5}


def test_concurrent_cached_labels_compute_once(monkeypatch):
    lock, calls = ArrivalLock(), []

    def slow(gm, k, seed):
        calls.append(1)
        lock.all_arrived.wait(WAIT)
        return {10: 1}

    monkeypatch.setattr(diverse, "_cache", {})
    monkeypatch.setattr(diverse, "_compute_lock", lock, raising=False)
    monkeypatch.setattr(diverse, "community_labels", slow)
    gm = _graph()
    results = _run_concurrently(lambda: diverse.cached_labels(gm, 1, 4, 0))
    assert len(calls) == 1
    assert results == [{10: 1}] * THREADS


class ArrivalGate:
    """`acquire/release` arayüzlü gerçek kilit; THREADS ilk (beklemesiz) denemede işaretlenir."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count_lock = threading.Lock()
        self._count = 0
        self.all_arrived = threading.Event()

    def acquire(self, blocking=True, timeout=-1):
        if not blocking:
            with self._count_lock:
                self._count += 1
                if self._count == THREADS:
                    self.all_arrived.set()
            return self._lock.acquire(blocking=False)
        return self._lock.acquire(timeout=timeout)

    def release(self):
        self._lock.release()


class FakeDb:
    def __init__(self):
        self.commits = []

    def commit(self):
        self.commits.append(1)


def _cfg(wait):
    return SimpleNamespace(list_lock_wait_seconds=wait)


def test_list_generation_runs_one_at_a_time(monkeypatch):
    gate, db, running, overlaps = ArrivalGate(), FakeDb(), [], []

    def slow(*args):
        running.append(1)
        overlaps.append(len(running))
        gate.all_arrived.wait(WAIT)  # diğerleri kilide gelene dek üretim sürer
        running.pop()
        return "liste"

    monkeypatch.setattr(service, "_list_lock", gate)
    monkeypatch.setattr(service, "_generate_list", slow)
    results = _run_concurrently(
        lambda: service.generate_list(db, None, None, _cfg(WAIT), None, None)
    )
    assert results == ["liste"] * THREADS
    assert overlaps == [1] * THREADS
    assert len(db.commits) == THREADS - 1  # yalnız bekleyenler bağlantıyı bırakır


def test_list_generation_gives_up_when_lock_stays_busy(monkeypatch):
    lock, db, calls = threading.Lock(), FakeDb(), []
    monkeypatch.setattr(service, "_list_lock", lock)
    monkeypatch.setattr(service, "_generate_list", lambda *a: calls.append(1))
    with lock, pytest.raises(service.ListBusy):
        service.generate_list(db, None, None, _cfg(0.01), None, None)
    assert calls == [] and len(db.commits) == 1
    assert lock.acquire(blocking=False)  # zaman aşımı kilidi bırakılmış bulur, sızıntı yok
    lock.release()


def test_list_lock_released_when_generation_fails(monkeypatch):
    lock = threading.Lock()

    def boom(*a):
        raise RuntimeError("x")

    monkeypatch.setattr(service, "_list_lock", lock)
    monkeypatch.setattr(service, "_generate_list", boom)
    with pytest.raises(RuntimeError):
        service.generate_list(FakeDb(), None, None, _cfg(1), None, None)
    assert not lock.locked()
