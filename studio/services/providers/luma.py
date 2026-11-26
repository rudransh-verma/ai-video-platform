"""Luma Dream Machine API."""
import requests
from django.conf import settings

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response

BASE = "https://api.lumalabs.ai/dream-machine/v1"


class LumaProvider(VideoProvider):
    name = "luma"
    durations = (5, 9)

    def is_configured(self):
        return bool(cfg.LUMA_API_KEY)

    def _headers(self):
        return {"Authorization": f"Bearer {cfg.LUMA_API_KEY}", "Content-Type": "application/json"}

    def submit(self, prompt, seconds, query="", image=None):
        body = {"prompt": prompt, "model": cfg.LUMA_MODEL, "aspect_ratio": "9:16",
                "duration": f"{self.pick_duration(seconds)}s", "resolution": "720p"}
        data = check_response(requests.post(f"{BASE}/generations", json=body, headers=self._headers(),
                                            timeout=60), "luma")
        if "id" not in data:
            raise ProviderError(f"luma: no id in {data}")
        return data["id"]

    def poll(self, job_id):
        data = check_response(requests.get(f"{BASE}/generations/{job_id}", headers=self._headers(),
                                           timeout=60), "luma")
        state = data.get("state")
        if state == "completed":
            return JobStatus("done", video_url=data["assets"]["video"])
        if state == "failed":
            return JobStatus("failed", error=data.get("failure_reason") or "failed")
        return JobStatus("pending")
