# Historia konwersacji z Claude

Dziennik sesji pracy z Claude nad tym repozytorium: co zlecono, co sprawdzono,
co zmieniono i co zostało otwarte. Służy do odtworzenia dotychczasowych prac
i kontynuowania ich w kolejnych sesjach. Nowe sesje dopisujemy na końcu pliku.

## Stan w skrócie (2026-11-02)

- Obraz `pbauer/docker-cleaner` (Docker Hub), amd64 + arm64, baza `python:3.14-slim` (Debian trixie).
- Zależności bezpośrednie przypięte w `requirements.txt`; przechodnie nie są przypięte,
  więc każdy build dociąga ich najnowsze wersje.
- CI (`.github/workflows/ci.yml`): testy → build → test dymny → push; automatyczna
  przebudowa 1. i 15. dnia miesiąca.
- Ostatni audyt CVE: 2026-11-30 — brak znanych podatności w zależnościach Pythona.
- Ostatnie wydanie: **1.0.1** (2026-11-02): GitHub Release i tag `v1.0.1` (→ `3b6e6d0`),
  obraz `pbauer/docker-cleaner:1.0.1` = `latest` (`sha256:521aefcbf273`, Python 3.14.10).

## Wcześniejsze prace (odtworzone z historii git, bez zapisu rozmów)

| Data | Co zrobiono |
|---|---|
| 2026-06-08 | Aplikacja (tryby `web` i `console`), build multi-arch, CI publikujące do Docker Hub. Pierwsza runda CVE: fastapi, starlette, python-multipart, pip; `apt-get upgrade` w Dockerfile; baza zmieniona na `python:3.14-slim`. |
| 2026-06-09 | Łagodna obsługa braku socketu Dockera, `WEB_AUTH_ENABLED`, dwujęzyczny panel (EN/PL), `docker-compose.hub.yml`, `DOCKERHUB.md`. |
| 2026-10-18 | Druga runda CVE: starlette (CVE-2026-54283, CVE-2026-54282), pydantic-settings (CVE-2026-58203), pytest (CVE-2025-71176). Mniejszy obraz: uvicorn bez extras, pip usunięty z runtime. CI na runnerach GitHuba z cykliczną przebudową i testem dymnym. Wydanie 1.0.0. |

## Sesja 2026-11-02: przegląd wersji bibliotek i CVE

**Prośba:** „sprawdź wersje bibliotek, cve, zaktualizuj jeśli potrzeba”.
**Gałąź:** `claude/vigilant-mendel-qpilsl`.

### Co sprawdzono i jak

- Pełne drzewo zależności (bezpośrednie i przechodnie) zainstalowane w venv z Pythonem 3.14
  i porównane z najnowszymi wersjami na PyPI.
- CVE: `pip-audit` 2.10.1 (baza PyPI/OSV) dla obecnego zestawu, nowego zestawu
  i pakietów z opublikowanego obrazu `latest`.
- Obraz bazowy: tagi `python` na Docker Hub. Listy pakietów Debiana i Pythona odczytane
  z opublikowanego obrazu jako dane, bez uruchamiania go.
- Akcje GitHub: najnowsze wersje główne według README i `package.json` repozytoriów akcji.
- Changelogi: FastAPI 0.144–0.162, Starlette 1.9–1.10, python-multipart 0.0.33,
  pydantic 2.14.2, pydantic-settings 2.16.2 (diff źródeł), python-dateutil 4.0.0,
  pytest 9.2.0, httpx2 2.16.0, CPython 3.14.8–3.14.10.

### Wyniki

- **Brak znanych CVE** w przypiętych i przechodnich zależnościach. Aktualizacja nie była
  wymuszona podatnościami.
- Opublikowany `latest` (przebudowa 2026-11-01) ma Pythona 3.14.10, czyli poprawki
  bezpieczeństwa z 3.14.8–3.14.10. Pakiety Debiana są co najmniej tak świeże jak
  w bazowym `python:3.14-slim` (tzdata 2026f zamiast 2026e). W obrazie nie ma pip.
- Akcje GitHub są na najnowszych wersjach głównych. `peter-evans/dockerhub-description`
  jest przypięta do SHA, które odpowiada v5.0.0 (najnowszej).
- Dostępne były nowsze wersje: fastapi 0.162.0, starlette 1.10.0, pydantic 2.14.2,
  pydantic-settings 2.16.2, python-multipart 0.0.33, tzdata 2026.6, pytest 9.2.0,
  httpx2 2.16.0. Starlette 1.9–1.10 przynosi utwardzenia: kodowanie `?`, `#`, `\` i `//`
  w `request.url`, porównywanie nazw hostów bez rozróżniania wielkości liter, `Range`
  obsługiwany tylko dla GET/HEAD.
- Zmiany łamiące w FastAPI 0.144–0.162 dotyczą formularzy, plików, `Body`, `**extra`
  oraz `openapi_prefix`/`root_path`. Aplikacja z nich nie korzysta.
- `python-multipart` był nieużywany: panel przyjmuje tylko JSON, a FastAPI wymaga tego
  pakietu wyłącznie dla parametrów `Form`/`File`.

### Zmiany

- `requirements.txt`: fastapi 0.143.3 → 0.162.0, starlette 1.8.0 → 1.10.0,
  pydantic 2.14.1 → 2.14.2, pydantic-settings 2.16.0 → 2.16.2, tzdata 2026.5 → 2026.6.
  **Usunięty python-multipart**, co zmniejsza powierzchnię ataku i liczbę alarmów
  skanerów. Komentarz w pliku mówi, kiedy go przywrócić.
- `requirements-dev.txt`: pytest 9.1.1 → 9.2.0, httpx2 2.13.1 → 2.16.0.
- Bez zmian: `Dockerfile` (`python:3.14-slim` to już 3.14.10) i workflowy CI.

### Weryfikacja

- `pytest`: 42/42 na Pythonie 3.14.6 (venv) i 3.14.10 (kontener `python:3.14-slim`
  bez sieci), z `-W error::DeprecationWarning`.
- `pip-audit` dla nowego zestawu: brak znanych podatności.
- Aplikacja uruchomiona lokalnie (`MODE=web`) z lokalnym demonem Dockera:
  `/healthz` zwraca `docker: true`, panel i pliki statyczne odpowiadają 200, działają
  lista obrazów i zapis ustawień, harmonogram cron (Europe/Warsaw) i interwał,
  Basic Auth (401/200). Żądania formularzowe na endpoint JSON dostają 422, a nie 500.

### Ograniczenia tej sesji

- Polityka sieci blokowała api.osv.dev, NVD, security-tracker.debian.org i repozytoria
  Debiana. Pakiety systemowe obrazu nie zostały przeskanowane skanerem CVE, bo zasady
  sesji nie pozwoliły uruchomić Trivy.
- Obraz nie był budowany lokalnie, bo `apt-get` w Dockerfile wymaga repozytoriów Debiana.
  Build i test dymny wykona CI po scaleniu do `main`.

### Do zrobienia / propozycje

- ~~Scalić `claude/vigilant-mendel-qpilsl` do `main`.~~ Zrobione, patrz niżej.
- ~~Opcjonalnie wydać 1.0.1 (tag `v1.0.1`) z sekcją „What's new” w `DOCKERHUB.md`.~~
  Zrobione poza samym tagiem, patrz „Wydanie 1.0.1”.
- Python 3.15 jest już dostępny (`python:3.15-slim`, 3.15.2). Wersja 3.14 jest nadal
  wspierana, więc przejście jest opcjonalne.

### Scalenie do `main`

- **Prośba:** „scal”.
- `main` przesunięty metodą fast-forward z `532fd3b` na `b560f1e` (bez commita
  scalającego i bez pull requesta; `main` nie miał nowych commitów).
- CI #16 (push na `main`) zakończone sukcesem: testy, build obrazu, test dymny
  (`/healthz` z `docker: true` i panel) oraz publikacja na Docker Hub.
- Tagi `latest` i `main` wskazują na `sha256:eeb6bbcad4b2` (amd64 + arm64,
  2026-11-02 09:44 UTC). Tag `1.0.0` bez zmian.
- Ten wpis trafił na `main` osobnym commitem tylko z dokumentacją; CI pomija zmiany
  w plikach `.md`, więc nie było ponownej przebudowy.

### Wydanie 1.0.1

- **Prośba:** „zrób to” (wydanie 1.0.1: tag `v1.0.1` i sekcja „What's new” w `DOCKERHUB.md`).
- Commit `fd8d4b0` „Release 1.0.1”: wersja 1.0.1 w `app/__init__.py`. FastAPI bierze teraz
  wersję z `app.__version__`, więc przy kolejnym wydaniu zmienia się ją w jednym miejscu.
  W `DOCKERHUB.md` doszła sekcja „What's new in 1.0.1”.
- `main` przesunięty metodą fast-forward na `fd8d4b0`. CI #17 zakończone sukcesem;
  `latest` i `main` na Docker Hub to `sha256:e4e25821807d` (1.0.1, Python 3.14.10,
  amd64 52,9 MB). Workflow „Docker Hub description” zsynchronizował opis repozytorium.
- Tagu `v1.0.1` nie dało się wypchnąć z sesji: proxy git odrzuca push tagów (HTTP 403),
  a narzędzia GitHub w sesji nie tworzą release'ów. Przygotowany został link do formularza
  GitHub Release z wypełnionym tytułem, tagiem (`target=main`) i notatkami.
- **Prośba:** „zatwierdzony formularz”. Właściciel opublikował release
  (<https://github.com/bauerpawel/docker-cleaner/releases/tag/v1.0.1>, 2026-11-02 12:15 UTC).
  GitHub utworzył lekki (nieadnotowany) tag `v1.0.1` na `3b6e6d0`, który od `fd8d4b0`
  różni się tylko tym plikiem.
- CI #18 (push tagu) zakończone sukcesem: testy, test dymny i publikacja. Na Docker Hub
  `1.0.1` i `latest` to `sha256:521aefcbf273` (amd64 52,9 MB, arm64 53,0 MB, Python 3.14.10).
  Przy tagu semver `docker/metadata-action` ustawia też `latest` (domyślne `latest=auto`);
  `main` zostaje na buildzie z `fd8d4b0` (`sha256:e4e25821807d`).
- Na przyszłość: w sesjach w chmurze push tagów jest blokowany, więc wydanie kończy
  właściciel — formularzem z wypełnionymi polami albo lokalnym `git push` tagu.

<details>
<summary>Notatki do wydania v1.0.1 (opublikowane w GitHub Release)</summary>

Maintenance release. Docker image: `pbauer/docker-cleaner:1.0.1` (also `latest`), `linux/amd64` + `linux/arm64`.

## 🔒 Security

- No known vulnerabilities in the full Python dependency tree (`pip-audit`, 2026-11-02). This release fixes no CVEs in Python packages; it brings updates and hardening.
- **Python 3.14.8 → 3.14.10** in the base image, with CPython security fixes: bundled libexpat 2.9.0, stricter `tarfile` extraction filters for link members, a race in `tempfile.TemporaryDirectory` cleanup that could delete files outside the directory, `http.cookiejar` domain checks for cookies with a negative `Version`, and `ssl` rejecting certificate chains with compromised eMudhra intermediate CA keys.
- **Starlette** 1.8.0 → 1.10.0 — hardening: `?`, `#`, `\` and a leading `//` are percent-encoded when building `request.url`; host names are matched case-insensitively in `Host` routing and `TrustedHostMiddleware`; `FileResponse` ignores `Range` on methods other than `GET`/`HEAD`.
- **`python-multipart` removed** — the panel accepts JSON only, and FastAPI needs this package only for form and file parameters. One package fewer to receive (and be flagged for) CVEs; it had six advisories in 2026.

## ⬆️ Dependency updates

FastAPI 0.143.3 → 0.162.0, Starlette 1.8.0 → 1.10.0, Pydantic 2.14.1 → 2.14.2, pydantic-settings 2.16.0 → 2.16.2, tzdata 2026.5 → 2026.6. Test dependencies: pytest 9.2.0, httpx2 2.16.0. FastAPI's breaking changes in this range affect form, file and `Body` parameters, which the panel doesn't use.

No configuration changes — existing `docker run` / compose setups work as before.

</details>

## Sesja 2026-11-30: przegląd i scalenie PR #2

**Prośba:** „sprawdź na github issue, pr, sprawdź co wnoszą, czego dotyczą po podaniu
podsumowania zapytaj się czy scalić”.

### Co było otwarte

- Issue: brak.
- PR #2 od `darkspike1988` (fork, pierwszy wkład): „fix: skip in-use dangling images
  (409 on every run) + optional RUN_ON_START”, 7 plików, +144/−9, dwa commity.

### Co wnosi PR #2

- **Poprawka:** w zakresie `dangling` kandydatami były też obrazy używane przez kontener
  (np. zatrzymany). Docker odrzucał je z `409 Conflict` przy każdym przebiegu (u autora
  124 ze 129 przebiegów z błędami). Nowa metoda `_used_image_ids()` zbiera ID używanych
  obrazów z `attrs["ImageID"]`/`attrs["Image"]` i filtruje nimi oba zakresy.
  W źródle docker-py 7.2.0 `Container.image` ustala ID tak samo, ale potem robi
  `images.get()` (jedno zapytanie na kontener) i rzuca `ImageNotFound`, gdy obrazu
  już nie ma; stare `getattr(..., None)` tego nie łapało, więc PR usuwa też ten błąd
  w zakresie `all`.
- **Nowa opcja `RUN_ON_START`** (domyślnie `true`, czyli bez zmiany zachowania):
  `false` wyłącza czyszczenie zaraz po starcie w trybie `console`.
- Testy: 2 nowe w `tests/test_docker_client.py`, 3 w nowym `tests/test_console.py`.

### Weryfikacja i scalenie

- Lokalnie testów z forka nie uruchomiono: tryb auto zablokował wykonanie obcego kodu.
  Kod przejrzany w całości.
- **Prośba:** „Zatwierdź CI, scal”, metodą rebase. Run CI dla PR (czekał na
  zatwierdzenie, `action_required`) zatwierdzony: `test` — 47 passed, `build` pominięty
  (PR).
- PR scalony metodą rebase 2026-11-30 13:38 UTC: `6592ae4` (fix) i `053f8d8` (feat)
  na `main`.
- CI po scaleniu (push na `main`, commit `053f8d8`) zakończone sukcesem: testy, build,
  test dymny i publikacja. Na Docker Hub `latest` i `main` to `sha256:a39335a99f63`
  (2026-11-30 13:40 UTC); `1.0.1` bez zmian (`sha256:521aefcbf273`). Uwaga: każdy push
  kodu na `main` przesuwa też `latest` (`type=raw,value=latest,enable={{is_default_branch}}`),
  więc `latest` nie oznacza ostatniego wydania.
- `RUN_ON_START` dopisany do tabeli zmiennych w `DOCKERHUB.md` z dopiskiem, że nie ma
  go w `1.0.1`, a jest w `latest` / `main`.

### Do zrobienia / propozycje

- `containers.list(all=True)` w `_used_image_ids()` robi inspect każdego kontenera
  i rzuca `NotFound`, gdy kontener zniknie w trakcie. Po PR dotyczy to też domyślnego
  zakresu `dangling`. Poprawka: `sparse=True` (wtedy `attrs` ma `ImageID`).
- `tests/test_console.py` ustawia prawdziwe handlery `SIGINT`/`SIGTERM` w procesie
  pytest i ich nie przywraca; lepiej podmienić `console.signal.signal` w teście.
- `getattr(settings, "run_on_start", True)` w `app/console.py` jest zbędne.
- Wydać 1.1.0 (nowa opcja + poprawka), żeby zmiany miały własny tag wersji.

## Sesja 2026-11-30: przegląd wersji bibliotek i CVE

**Prośba:** „sprawdź wersje bibliotek, cve, zaktualizuj jeśli potrzeba”.
**Gałąź:** `claude/deps-2026-11-30`.

### Co sprawdzono i jak

- Pełne drzewo zależności w świeżym venv z Pythonem 3.14.10, porównane z PyPI
  (`pip list --outdated`), osobno dla obecnego i nowego zestawu.
- CVE: `pip-audit` 2.10.1 z bazą PyPI i z bazą OSV (tym razem osiągalną) dla obu
  zestawów. Alerty Dependabota na GitHubie: brak.
- Obraz bazowy: tagi `python` na Docker Hub. Konfiguracja opublikowanego `latest`
  (amd64) odczytana z rejestru jako dane, bez uruchamiania.
- Akcje GitHub: najnowsze wydania z API GitHuba.
- Changelogi: croniter 7.0.0 (z przewodnikiem „Upgrading to 7.0”), FastAPI 0.163–0.165,
  uvicorn 0.55.0, pydantic 2.14.4, pydantic-settings 2.16.3, httpx2.

### Wyniki

- **Brak znanych CVE** w obecnym i nowym zestawie (obie bazy). Aktualizacja nie była
  wymuszona podatnościami.
- pydantic-settings 2.16.3 naprawia problem bezpieczeństwa bez numeru CVE w chwili
  sprawdzania: `SecretsSettingsSource` podążał za symlinkami wychodzącymi poza
  `secrets_dir`. Aplikacja nie używa `secrets_dir` (tylko zmienne środowiskowe),
  więc problem jej nie dotyczył.
- croniter 7.0.0 zmienia znaczenie niektórych wyrażeń (np. `59/15`) i odrzuca
  niektóre wcześniej akceptowane. Aplikacja używa croniter tylko do
  `croniter.is_valid()` w `validate_runtime`; harmonogram wykonuje APScheduler.
  Na próbce 13 wyrażeń jedyna różnica 6.2.4 → 7.0.0: odrzucana jest niełamliwa spacja
  między polami (APScheduler ją akceptuje). Zmiana bezpieczna.
- FastAPI 0.164 dodaje `max_body_size`, domyślnie `None` (bez limitu, jak dotąd).
  0.165 dodaje limity formularzy, których panel nie używa.
- uvicorn 0.55.0: koniec wsparcia Pythona 3.10 (obraz ma 3.14), access log pokazuje
  ścieżkę tak, jak wysłał ją klient (`raw_path`), szybszy keep-alive.
- httpx2 2.17.0 jest w changelogu na GitHubie (2026-11-30), ale nie było go jeszcze
  na PyPI; użyto 2.16.2.
- `python:3.14-slim` to nadal 3.14.10 (przebudowa 2026-11-27); 3.15.2 dostępny,
  przejście opcjonalne. Opublikowany `latest` zbudowany 2026-11-30 13:39 UTC
  z Pythonem 3.14.10 i `apt-get upgrade`.
- Akcje GitHub na najnowszych wersjach głównych; `peter-evans/dockerhub-description`
  przypięta do SHA v5.0.0 (najnowsza).

### Zmiany

- `requirements.txt`: fastapi 0.162.0 → 0.165.0, uvicorn 0.54.0 → 0.55.0,
  croniter 6.2.4 → 7.0.0, pydantic 2.14.3 → 2.14.4, pydantic-settings 2.16.2 → 2.16.3.
- `requirements-dev.txt`: httpx2 2.16.0 → 2.16.2.
- Bez zmian: `Dockerfile`, workflowy CI, starlette 1.10.0 (najnowsza).

### Weryfikacja

- `pytest -W error::DeprecationWarning`: 47/47 na nowym i na obecnym zestawie
  (Python 3.14.10, Windows). `pip check` bez konfliktów.
- `pip-audit` dla nowego zestawu: brak znanych podatności (PyPI i OSV).

### Ograniczenia tej sesji

- Brak lokalnego Dockera: obraz nie był budowany lokalnie ani skanowany skanerem CVE
  pakietów systemowych. Build i test dymny wykona CI.

### Znalezione błędy (istniały przed aktualizacją, niezależne od niej)

- **Walidacja crona przepuszcza wyrażenia, których APScheduler nie przyjmuje**
  (`@daily`, `0 0 * * 7`, `59/15 * * * *`). Sprawdzone: zapis `@daily` w panelu
  z włączonym `auto_clean` kończy się błędem 500, ale wartość już trafiła do
  `settings.json`, więc po restarcie aplikacja nie startuje
  (`ValueError: Wrong number of fields`).
- **Numeryczny dzień tygodnia działa inaczej niż w cronie.**
  `CronTrigger.from_crontab` w APScheduler 3.x liczy dni od poniedziałku = 0:
  `0 3 * * 0` uruchamia się w poniedziałki (cron: niedziela), `0 3 * * 1-5` od wtorku
  do soboty (cron: pon–pt). Nazwy (`sun`, `mon-fri`) działają poprawnie.

### Poprawka błędów crona

- **Prośba:** „Napraw osobnym commitem” (oba błędy, usunięcie croniter).
- Nowy moduł `app/cron.py` z `crontab_trigger()`: jedyny parser wyrażeń cron, używany
  przez harmonogram i przez `validate_runtime`. Pole dnia tygodnia jest czytane jak
  w cronie (`0` i `7` = niedziela, zakresy, listy, `*/n`, zakresy przez koniec tygodnia
  jak `sat-sun`) i przekazywane do APScheduler jako nazwy dni. Pozostałe pola parsuje
  APScheduler.
- `validate_runtime` odrzuca wszystko, czego harmonogram nie uruchomi (`@daily`,
  `59/15 * * * *`, `1#2`), więc panel zwraca 400 i niczego nie zapisuje.
- `load_runtime_config` pomija `settings.json`, który nie przechodzi walidacji (np. zapisany
  przez starszą wersję), z ostrzeżeniem w logu, i używa ustawień z env. Kontener, który
  wpadł w ten błąd, wstaje po aktualizacji.
- **croniter usunięty** z `requirements.txt`; razem z nim znika python-dateutil.
- Zmiana zachowania: kto miał numeryczny dzień tygodnia, dostaje teraz dzień zgodny
  z cronem (np. `0 3 * * 0` w niedziele zamiast w poniedziałki).
- Pozostała różnica wobec klasycznego crona, opisana w README i `DOCKERHUB.md`: gdy
  ustawione są dzień miesiąca i dzień tygodnia, muszą pasować oba (APScheduler), a cron
  uruchamia przy dowolnym z nich.
- TDD: najpierw ekstrakcja `crontab_trigger()` bez zmiany zachowania (47/47), potem
  25 nowych testów (`tests/test_cron.py`, `test_config.py`, `test_web.py`); 14 z nich
  failowało z oczekiwanych powodów (dzień przesunięty o jeden, `7` odrzucane, 500 w panelu).
  Po poprawce 72/72 z `-W error::DeprecationWarning`, także w świeżym venv bez croniter.
  `pip-audit`: brak znanych podatności.

## Sesja 2026-12-05: serializacja i anulowanie czyszczenia

**Prośba:** naprawić nakładające się czyszczenia. Panel i harmonogram mogły
uruchomić dwa przebiegi naraz, więc ta sama partia obrazów była usuwana
dwukrotnie (błędy w logu parami), a zapis ustawień w trakcie czyszczenia
przerywał harmonogram i zostawiał przebieg w połowie bez wpisu do `cleanup.log`.
Cel: czyszczenie ma być szeregowane, anulowalne i widoczne w `/api/status`.

### Co było przyczyną

- `POST /api/clean/run` i zadanie harmonogramu wywoływały `run_cleanup()`
  bezpośrednio — bez żadnej mutex. Ręczne kliknięcie w trakcie planowanego
  przebiegu dawało dwa równoległe listy kandydatów i podwójne `remove_image`.
- Zapis ustawień wywoływał `scheduler.apply()`, które robi
  `add_job(replace_existing=True)` — APScheduler mógł nadpisać/odwołać zadanie
  w trakcie wykonywania, a przebieg nie miał snapshotu konfiguracji.
- Brak ścieżki zamykającej: `lifespan` tylko `scheduler.shutdown(wait=False)`,
  więc ewentualny wątek czyszczenia zostawał w tle, a `run_cleanup` mógł nie
  dopisać logu.

### Zmiany

- **`app/runner.py` (nowy):** `CleanupRunner` to jedyna ścieżka wejścia dla
  panelu, `POST /api/clean/run`, harmonogramu i trybu konsolowego.
  - `run(wait=True)` blokuje do końca i zwraca podsumowanie przebiegu;
    gdy inny już trwał — zwraca **jego** wynik z `reused_existing=True`
    (bez drugiego usuwania). `run(wait=False)` (harmonogram) albo startuje
    przebieg, albo zgłasza `status="already_running"` — bez kolejki.
  - Na starcie robi `copy.deepcopy(config)`, więc trwający przebieg kończy się
    na konfiguracji z momentu startu.
  - `defer(callback)` wykonuje callback od razu lub po zakończeniu przebiegu
    (używane przez zapis ustawień do odroczenia `scheduler.apply`).
  - `shutdown(timeout)` prosi przebieg o anulowanie i czeka na wątek
    (wątek daemon, więc proces nie utknie, nawet gdy operacja Dockera wisi).
- **`app/cleaner.py`:** `run_cleanup(..., cancel_event=None)` sprawdza event
  przed listowaniem i przed każdym obrazem. Po anulowaniu przerywa pętlę, nie
  uruchamia prune build cache i — mimo częściowego przebiegu — zapisuje
  **kompletną** linię logu z `"cancelled": true`.
- **`app/web/app.py`:**
  - `/api/clean/run` przyjmuje opcjonalne `{"wait": true, "dry_run": false}`
    (brak ciała = dotychczasowe zachowanie: czeka i zwraca podsumowanie).
    Gdy trwa inny przebieg i `wait=false` → HTTP 409, `status=already_running`.
    Odpowiedź zachowuje wszystkie dotychczasowe pola i dodaje m.in.
    `run_id`, `trigger`, `status`, `started_at`, `finished_at`, `cancelled`.
  - `PUT /api/settings` zapisuje plik i odracza `scheduler.apply` przez
    `runner.defer()`; odpowiedź ma `schedule_update_pending`. Gdy odroczono,
    `next_run` liczy `preview_next_run()` dla nowej konfiguracji.
  - `/api/status` dokłada `running`, `run_id`, `trigger`, `started_at`,
    `cancel_requested`, `last_run` (istniejące pola bez zmian).
  - `lifespan` zamyka najpierw harmonogram, potem runner (anulowanie + join).
- **`app/console.py`:** start i harmonogram też przez `CleanupRunner`.
- **`app/scheduler.py`:** nowe `preview_next_run(config)` (hipotetyczny termin
  bez zmiany zadań).
- **`app/web/static/app.js`:** pasek statusu pokazuje „Czyszczenie w toku…”
  (EN/PL), gdy `running=true`.
- **Docs:** tabela API w `README.md`/`README.pl.md` opisuje `wait`/`dry_run`/
  409 i zachowanie przy zapisie ustawień w trakcie czyszczenia.

### Weryfikacja

- `pytest`: **90/90** (było 72). Nowe testy:
  `tests/test_runner.py` (mutex, współdzielenie wyniku, snapshot, `defer`,
  anulowanie, status, błąd), 6 w `tests/test_web.py` (zgodność odpowiedzi,
  równoległe `/api/clean/run` → 409 i brak podwójnego usuwania, wyzwolenie
  harmonogramu pominięte w trakcie, odroczony zapis ustawień, czysty status,
  zamknięcie z anulowaniem) i 2 w `tests/test_cleaner.py` (anulowanie przed
  startem i w trakcie — kompletna linia logu).
- Testy równoległe uruchomione 5× pod rząd — stabilne.
- `node --check` (składnia) dla `app/web/static/app.js`.
- Ograniczenie: w środowisku sesji nie ma lokalnego demona Dockera, więc nie
  przeprowadzono testu z prawdziwym `remove_image`; wszystko na atrapie.
