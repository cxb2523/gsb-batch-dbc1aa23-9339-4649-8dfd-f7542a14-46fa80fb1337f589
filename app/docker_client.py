"""Cienki wrapper nad docker-py.

Cała reszta aplikacji rozmawia z Dockerem wyłącznie przez ten moduł, dzięki
czemu logikę da się testować na atrapie (fake) bez prawdziwego demona.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Optional

import docker

_CREATED_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$"
)


def parse_created(raw: Optional[str]) -> Optional[datetime]:
    """Parsuje pole ``Created`` Dockera (z nanosekundami i ``Z``) na datetime UTC."""
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    match = _CREATED_RE.match(text)
    if not match:
        return None
    base, frac, tz = match.groups()
    if frac:
        frac = (frac + "000000")[:6]  # ucinamy nanosekundy do mikrosekund
        base = f"{base}.{frac}"
    try:
        dt = datetime.fromisoformat(base + (tz or ""))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def image_info(image) -> dict:
    """Buduje serializowalny opis obrazu z obiektu docker-py ``Image``."""
    attrs = getattr(image, "attrs", {}) or {}
    created = parse_created(attrs.get("Created"))
    now = datetime.now(timezone.utc)
    age_seconds = (now - created).total_seconds() if created else None
    short_id = (getattr(image, "short_id", "") or "").replace("sha256:", "")
    return {
        "id": image.id,
        "short_id": short_id,
        "tags": list(getattr(image, "tags", []) or []),
        "size": int(attrs.get("Size", 0) or 0),
        "created": created.isoformat() if created else None,
        "age_seconds": age_seconds,
    }


class DockerUnavailableError(RuntimeError):
    """Demon Dockera jest nieosiągalny (najczęściej brak montażu socketu)."""


_SOCKET_HINT = (
    "Nie można połączyć się z demonem Dockera. Zamontuj socket w kontenerze: "
    "-v /var/run/docker.sock:/var/run/docker.sock "
    "(w Portainerze: Volumes → bind, host i kontener = /var/run/docker.sock)."
)


class DockerClient:
    """Operacje na obrazach potrzebne aplikacji."""

    def __init__(self, client=None):
        # Połączenie nawiązujemy leniwie — brak socketu nie wywala startu aplikacji.
        self._client = client

    @property
    def client(self):
        if self._client is None:
            try:
                self._client = docker.from_env()
            except docker.errors.DockerException as exc:
                raise DockerUnavailableError(_SOCKET_HINT) from exc
        return self._client

    # -- odczyt ---------------------------------------------------------------

    def list_unused_images(self, scope: str = "dangling") -> List[dict]:
        # Obraz używany przez kontener (także zatrzymany) nigdy nie jest kandydatem —
        # również w zakresie "dangling": Docker i tak odrzuci usunięcie (409),
        # a każdy przebieg kończyłby się błędem.
        used_ids = self._used_image_ids()
        if scope == "all":
            images = self.client.images.list()
        else:
            images = self.client.images.list(filters={"dangling": True})
        return [image_info(img) for img in images if img.id not in used_ids]

    def _used_image_ids(self) -> set:
        """ID obrazów, do których odwołuje się jakikolwiek kontener (running/stopped).

        Czytamy ``attrs["Image"]`` (ID obrazu z listy kontenerów) zamiast
        ``container.image`` — to drugie robi osobne zapytanie o każdy obraz
        i rzuca ``ImageNotFound``, gdy obraz kontenera już nie istnieje.
        """
        used_ids = set()
        for container in self.client.containers.list(all=True):
            attrs = getattr(container, "attrs", None) or {}
            image_id = attrs.get("ImageID") or attrs.get("Image")
            if image_id:
                used_ids.add(image_id)
        return used_ids

    def disk_usage(self) -> dict:
        return self.client.df()

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except (DockerUnavailableError, docker.errors.DockerException, OSError):
            return False

    # -- zapis ----------------------------------------------------------------

    def remove_image(self, image_id: str, force: bool = False) -> None:
        self.client.images.remove(image=image_id, force=force, noprune=False)

    def prune_build_cache(self) -> dict:
        result = self.client.api.prune_builds()
        return result if isinstance(result, dict) else {}
