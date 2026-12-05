"""Look up a repository's visibility on GitHub, with a small on-disk cache.

Uses `gh api repos/OWNER/REPO`, so it sees exactly what the agent's own GitHub login can see. A 404 (a
private repo this login cannot read, or a typo), a network error or a missing `gh` all return None, and the
registry then fails closed. Results are cached for a day; a repository that changes visibility is picked up
after that, or at once with `flowguard cache clear`.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

Runner = Callable[..., subprocess.CompletedProcess]
VALID = ("public", "internal", "private")


class GitHubLookup:
    def __init__(self, cache_path: Path, ttl: float = 86400, runner: Runner = subprocess.run, timeout: float = 4):
        self.cache_path = Path(cache_path)
        self.ttl = ttl
        self.runner = runner
        self.timeout = timeout

    def _cache(self) -> dict[str, list]:
        try:
            return json.loads(self.cache_path.read_text())
        except (OSError, ValueError):
            return {}

    def __call__(self, name: str) -> str | None:
        key = name.lower()
        cache = self._cache()
        hit = cache.get(key)
        if hit and time.time() - hit[1] < self.ttl:
            return hit[0]
        try:
            out = self.runner(["gh", "api", f"repos/{name}", "--jq", ".visibility"],
                              capture_output=True, text=True, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired):
            return None
        vis = out.stdout.strip().lower() if out.returncode == 0 else ""
        if vis not in VALID:
            return None  # not cached: the next call tries again
        cache[key] = [vis, time.time()]
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(cache, indent=1))
        return vis

    def clear(self) -> None:
        self.cache_path.unlink(missing_ok=True)
