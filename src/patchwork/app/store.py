"""Idempotency: remember which webhook deliveries and issues the app has already taken."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

_DELIVERY = re.compile(r"^[A-Za-z0-9-]{8,64}$")


class DeliveryStore:
    """File-backed claims. ``claim`` is atomic (``O_EXCL``), so a replay loses the race."""

    def __init__(self, root: Path) -> None:
        self.root = root
        for sub in ("deliveries", "issues"):
            (root / sub).mkdir(parents=True, exist_ok=True)

    def _claim(self, path: Path, note: str = "") -> bool:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w") as fh:
            fh.write(note)
        return True

    def claim_delivery(self, delivery_id: str) -> bool:
        """True the first time a ``X-GitHub-Delivery`` id is seen. Malformed ids are refused."""
        if not _DELIVERY.fullmatch(delivery_id):
            return False
        return self._claim(self.root / "deliveries" / delivery_id)

    def claim_issue(self, repo: str, number: int) -> bool:
        """True the first time this issue is taken; delete its file to run it again."""
        return self._claim(self.root / "issues" / f"{repo.replace('/', '__')}-{int(number)}.json")

    def finish_issue(self, repo: str, number: int, **info: str) -> None:
        path = self.root / "issues" / f"{repo.replace('/', '__')}-{int(number)}.json"
        path.write_text(json.dumps(info))
