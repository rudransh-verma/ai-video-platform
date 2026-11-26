from dataclasses import dataclass, field
from pathlib import Path

import requests
from django.conf import settings

from studio.conf import cfg


class ProviderError(Exception):
    """Raised for failures where trying again (or another provider) may help."""


class ProviderNotConfigured(ProviderError):
    pass


@dataclass
class JobStatus:
    state: str  # "pending" | "done" | "failed"
    video_url: str | None = None
    error: str | None = None
    download_headers: dict = field(default_factory=dict)


class VideoProvider:
    name = "base"
    durations = (5,)  # clip lengths the API accepts, seconds
    stock = False  # stock footage may be landscape; it gets cropped to 9:16
    supports_image = False  # can start from a given first frame (needed for character skits)

    def is_configured(self) -> bool:
        raise NotImplementedError

    def submit(self, prompt: str, seconds: float, query: str = "", image: bytes | None = None) -> str:
        """Start generation, return a job id. `image` (PNG bytes) is the first frame, if supported."""
        raise NotImplementedError

    def poll(self, job_id: str) -> JobStatus:
        raise NotImplementedError

    def pick_duration(self, seconds: float) -> int:
        longer = [d for d in self.durations if d >= seconds]
        return min(longer) if longer else max(self.durations)

    def cost(self, seconds: float) -> float:
        return cfg.PROVIDER_COST_PER_SECOND.get(self.name, 0.0) * self.pick_duration(seconds)

    def download(self, status: JobStatus, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with requests.get(status.video_url, headers=status.download_headers, stream=True, timeout=300,
                          allow_redirects=True) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        return dest


def check_response(resp: requests.Response, provider: str):
    if resp.status_code >= 400:
        raise ProviderError(f"{provider} HTTP {resp.status_code}: {resp.text[:500]}")
    return resp.json()
