"""Offline provider that renders a test pattern with FFmpeg. Handy for local dry runs and tests."""
import subprocess
from pathlib import Path

from .base import JobStatus, VideoProvider


class FakeProvider(VideoProvider):
    name = "fake"
    durations = (4, 6, 8)
    supports_image = True

    def is_configured(self):
        return True

    def submit(self, prompt, seconds, query="", image=None):
        return f"fake:{self.pick_duration(seconds)}"

    def poll(self, job_id):
        return JobStatus("done", video_url=job_id)

    def download(self, status, dest: Path):
        dest.parent.mkdir(parents=True, exist_ok=True)
        seconds = status.video_url.split(":")[1]
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=s=720x1280:r=24:d={seconds}",
             "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(dest)],
            check=True,
        )
        return dest
