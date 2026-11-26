"""Runway API text-to-video and image-to-video."""
import base64

import requests
from django.conf import settings

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response

BASE = "https://api.dev.runwayml.com/v1"


class RunwayProvider(VideoProvider):
    name = "runway"
    durations = (5, 10)
    supports_image = True

    def is_configured(self):
        return bool(cfg.RUNWAY_API_KEY)

    def _headers(self):
        return {"Authorization": f"Bearer {cfg.RUNWAY_API_KEY}", "X-Runway-Version": "2024-11-06"}

    def submit(self, prompt, seconds, query="", image=None):
        body = {"model": cfg.RUNWAY_MODEL, "promptText": prompt[:1000], "ratio": "720:1280",
                "duration": self.pick_duration(seconds)}
        endpoint = "text_to_video"
        if image:
            endpoint = "image_to_video"
            body["promptImage"] = "data:image/png;base64," + base64.b64encode(image).decode()
        data = check_response(requests.post(f"{BASE}/{endpoint}", json=body, headers=self._headers(),
                                            timeout=60), "runway")
        if "id" not in data:
            raise ProviderError(f"runway: no task id in {data}")
        return data["id"]

    def poll(self, job_id):
        data = check_response(requests.get(f"{BASE}/tasks/{job_id}", headers=self._headers(), timeout=60), "runway")
        status = data.get("status")
        if status == "SUCCEEDED" and data.get("output"):
            return JobStatus("done", video_url=data["output"][0])
        if status in ("FAILED", "CANCELLED"):
            return JobStatus("failed", error=data.get("failure") or status)
        return JobStatus("pending")
