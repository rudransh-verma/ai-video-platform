"""Google Veo through the Gemini API (long-running operation)."""
import base64

import requests
from django.conf import settings

from studio.conf import cfg

from .base import JobStatus, ProviderError, VideoProvider, check_response

BASE = "https://generativelanguage.googleapis.com/v1beta"


class VeoProvider(VideoProvider):
    name = "veo"
    durations = (4, 6, 8)
    supports_image = True

    def is_configured(self):
        return bool(cfg.VEO_API_KEY)

    def _headers(self):
        return {"x-goog-api-key": cfg.VEO_API_KEY, "Content-Type": "application/json"}

    def submit(self, prompt, seconds, query="", image=None):
        instance = {"prompt": prompt}
        if image:
            instance["image"] = {"bytesBase64Encoded": base64.b64encode(image).decode(), "mimeType": "image/png"}
        body = {
            "instances": [instance],
            "parameters": {"aspectRatio": "9:16", "durationSeconds": self.pick_duration(seconds),
                           "resolution": cfg.VEO_RESOLUTION or "720p",
                           "personGeneration": "allow_adult" if image else "allow_all"},
        }
        resp = requests.post(f"{BASE}/models/{cfg.VEO_MODEL}:predictLongRunning", json=body,
                             headers=self._headers(), timeout=60)
        data = check_response(resp, "veo")
        if "name" not in data:
            raise ProviderError(f"veo: no operation name in {data}")
        return data["name"]

    def poll(self, job_id):
        data = check_response(requests.get(f"{BASE}/{job_id}", headers=self._headers(), timeout=60), "veo")
        if not data.get("done"):
            return JobStatus("pending")
        if "error" in data:
            return JobStatus("failed", error=str(data["error"]))
        samples = data.get("response", {}).get("generateVideoResponse", {}).get("generatedSamples") or []
        if not samples:
            return JobStatus("failed", error=f"veo returned no video (maybe filtered): {str(data)[:300]}")
        return JobStatus("done", video_url=samples[0]["video"]["uri"],
                         download_headers={"x-goog-api-key": cfg.VEO_API_KEY})
