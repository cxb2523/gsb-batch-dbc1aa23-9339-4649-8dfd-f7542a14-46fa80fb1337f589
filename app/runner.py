"""Pojedyncze wykonanie czyszczenia — serializacja, współdzielenie wyniku, anulowanie.

Czyszczenie jest operacją kosztowną i nieodwracalną, więc w danej chwili może
trwać tylko jedno. ``CleanupRunner`` jest jedynym punktem wejścia dla trybu
konsolowego, harmonogramu i ręcznego ``POST /api/clean/run``:

* pierwsze wywołanie startuje przebieg w tle i zapisuje **snapshot**
  konfiguracji na moment startu,
* kolejne wywołania nie startują drugiego przebiegu i nie czekają w kolejce —
  czekający klient (``wait=True``) dostaje wynik trwającego przebiegu, a wołający
  bez czekania (``wait=False``, harmonogram) dostaje ``status=already_running``,
* przy zamykaniu procesu ``shutdown()`` prosi przebieg o anulowanie
  (``cancel_event``) i czeka na jego zakończenie, dzięki czemu ``run_cleanup``
  zdąży zapisać kompletną linię logu — nawet jeśli usunął tylko część obrazów.

Dzięki temu ten sam obraz nie jest usuwany dwa razy przez dwa nakładające się
przebiegi, a zamiana ustawień w trakcie czyszczenia nie zmienia jego zachowania
w połowie.
"""

from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime, timezone
from threading import Event, Lock, Thread
from typing import Callable, List, Optional

logger = logging.getLogger("docker_cleaner.runner")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class _Run:
    """Stan jednego, aktualnie wykonywanego przebiegu."""

    def __init__(self, run_id: str, trigger: str, config, started_at: str):
        self.run_id = run_id
        self.trigger = trigger
        self.config = config
        self.started_at = started_at
        self.cancel_event = Event()
        self.cancel_requested = False
        self.finished = Event()
        self.summary: Optional[dict] = None
        self.error: Optional[BaseException] = None
        self.finished_at: Optional[str] = None
        self.thread: Optional[Thread] = None


class CleanupRunner:
    """Serializuje czyszczenie i udostępnia jego stan do ``/api/status``."""

    def __init__(
        self,
        docker_client,
        data_dir: Optional[str] = None,
        cleanup_func: Optional[Callable[..., dict]] = None,
    ):
        self._client = docker_client
        self._data_dir = data_dir
        # Brak wprost podanej funkcji → rozwiązujemy ``app.cleaner.run_cleanup``
        # przy każdym wywołaniu, więc podmiana (test/monkeypatch) działa też
        # po skonstruowaniu runnera.
        self._cleanup = cleanup_func
        self._lock = Lock()
        self._active: Optional[_Run] = None
        self._last: Optional[dict] = None
        self._pending: List[Callable[[], None]] = []
        self._closing = False

    # -- uruchamianie ---------------------------------------------------------

    def run(
        self,
        config,
        trigger: str = "manual",
        *,
        wait: bool = True,
        dry_run: bool = False,
    ) -> dict:
        """Uruchamia albo dołącza do trwającego czyszczenia.

        ``wait=True`` (ręczne ``/api/clean/run``): blokuje do końca przebiegu i
        zwraca jego podsumowanie. Jeśli inny przebieg już trwał, zwrócone
        podsumowanie pochodzi z niego i ma ``reused_existing=True``.

        ``wait=False`` (harmonogram): tylko startuje przebieg albo zgłasza
        ``status="already_running"`` — nigdy nie tworzy kolejki.
        """
        with self._lock:
            if self._closing:
                return {
                    "status": "closing",
                    "running": False,
                    "trigger": trigger,
                }
            active = self._active
            reused = active is not None
            if active is None:
                # Snapshot: późniejsza zmiana ``runtime`` (np. zapis ustawień
                # w panelu) nie może zmienić przebiegu w połowie.
                snapshot = copy.deepcopy(config)
                active = _Run(
                    run_id=uuid.uuid4().hex,
                    trigger=trigger,
                    config=snapshot,
                    started_at=_now_iso(),
                )
                self._active = active
                # Daemon: nawet gdy operacja Dockera zawiesi się ponad timeout
                # ``shutdown()``, proces nie utknie czekając na wątek w tle.
                active.thread = Thread(
                    target=self._execute,
                    args=(active, dry_run),
                    name=f"cleanup-{active.run_id}",
                    daemon=True,
                )
                active.thread.start()

        if not wait:
            return {
                "status": "already_running" if reused else "started",
                "running": True,
                "run_id": active.run_id,
                "trigger": active.trigger,
                "reused_existing": reused,
            }

        active.finished.wait()
        result = self._result(active)
        result["reused_existing"] = reused
        if active.error is not None:
            # Zachowujemy dotychczasowe zachowanie endpointu: błąd Dockera
            # leci do klienta (np. 503), zamiast być schowany w podsumowaniu.
            raise active.error
        return result

    def _execute(self, run: _Run, dry_run: bool) -> None:
        try:
            cleanup = self._cleanup
            if cleanup is None:
                from .cleaner import run_cleanup as cleanup  # późne wiązanie
            summary = cleanup(
                self._client,
                run.config,
                data_dir=self._data_dir,
                dry_run=dry_run,
                cancel_event=run.cancel_event,
            )
            run.summary = summary
        except BaseException as exc:  # noqa: BLE001 — przekazujemy do czekających
            run.error = exc
            logger.exception("Czyszczenie zakończone błędem")
        finally:
            run.finished_at = _now_iso()
            with self._lock:
                if self._active is run:
                    self._active = None
                # Również błąd jest stanem do zaobserwowania w ``/api/status``.
                if run.summary is not None or run.error is not None:
                    self._last = self._result(run)
                callbacks = [] if self._closing else self._pending
                self._pending = []
            # Budzimy czekających przed wywołaniem callbacków harmonogramu:
            # odpowiedź HTTP nie czeka na re-planowanie kolejnego przebiegu.
            run.finished.set()
            for callback in callbacks:
                try:
                    callback()
                except Exception:  # noqa: BLE001 — błąd harmonogramu nie psuje wyniku
                    logger.exception("Nie udało się zastosować odroczonego harmonogramu")

    def _result(self, run: _Run) -> dict:
        """Podsumowanie przebiegu + metadane (zgodne wstecz z ``run_cleanup``)."""
        summary = dict(run.summary) if run.summary is not None else {}
        summary.setdefault("timestamp", run.finished_at or _now_iso())
        summary.setdefault("cancelled", False)
        summary["run_id"] = run.run_id
        summary["trigger"] = run.trigger
        summary["started_at"] = run.started_at
        summary["finished_at"] = run.finished_at
        summary["status"] = "failed" if run.error is not None else "completed"
        if run.error is not None:
            summary.setdefault("error", str(run.error))
        if run.cancel_requested:
            summary["cancel_requested"] = True
        return summary

    # -- stan i odroczone re-planowanie ---------------------------------------

    def is_running(self) -> bool:
        with self._lock:
            return self._active is not None

    def status(self) -> dict:
        """Stan dla ``GET /api/status`` — zawsze tanie, bez zapytań do Dockera."""
        with self._lock:
            active = self._active
            last = dict(self._last) if self._last is not None else None
            if active is None:
                return {
                    "running": False,
                    "run_id": None,
                    "trigger": None,
                    "started_at": None,
                    "cancel_requested": False,
                    "last_run": last,
                }
            return {
                "running": True,
                "run_id": active.run_id,
                "trigger": active.trigger,
                "started_at": active.started_at,
                "cancel_requested": active.cancel_requested,
                "last_run": last,
            }

    def defer(self, callback: Callable[[], None]) -> bool:
        """Wykonuje callback teraz albo po zakończeniu trwającego przebiegu.

        Zwraca ``True``, gdy callback został odroczony. Używane przez zapis
        ustawień: re-planowanie harmonogramu nie może przerywać czyszczenia,
        więc nowa konfiguracja wchodzi w życie dopiero po jego zakończeniu.
        """
        with self._lock:
            if self._closing:
                return False
            if self._active is not None:
                self._pending.append(callback)
                return True
        callback()
        return False

    # -- zamykanie ------------------------------------------------------------

    def shutdown(self, timeout: Optional[float] = 5.0) -> bool:
        """Anuluje i czeka na trwający przebieg; zwraca ``True`` gdy się zakończył.

        Anulowanie jest kooperatywne: ``run_cleanup`` przerywa pętlę między
        obrazami i zapisuje kompletną linię logu z ``"cancelled": true``.
        """
        with self._lock:
            self._closing = True
            active = self._active
            self._pending = []
        if active is None:
            return True
        active.cancel_requested = True
        active.cancel_event.set()
        if active.thread is not None:
            active.thread.join(timeout)
        finished = active.finished.is_set()
        if not finished:
            logger.warning(
                "Czyszczenie %s nadal trwa po upływie %.1fs od żądania anulowania — "
                "zakończy się w tle po zwolnieniu bieżącej operacji Dockera.",
                active.run_id,
                timeout if timeout is not None else 0.0,
            )
        return finished
