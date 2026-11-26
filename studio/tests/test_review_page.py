import pytest
from django.contrib.auth.models import User
from django.test import Client

from studio import tasks
from studio.models import Video

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def staff():
    client = Client()
    client.force_login(User.objects.create_user("owner", password="x", is_staff=True))
    return client


@pytest.fixture
def web_only(settings):
    settings.TELEGRAM_BOT_TOKEN = None
    settings.TELEGRAM_CHAT_ID = None


def test_review_page_needs_login(config):
    resp = Client().get("/review/")
    assert resp.status_code == 302 and "/admin/login/" in resp["Location"]


def test_web_only_approval_flow(config, claude, http, staff, web_only):
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.AWAITING_APPROVAL and video.approval_requested_at
    assert http.telegram.sent == []  # no bot configured, nothing sent

    listing = staff.get("/review/")
    assert video.title in listing.content.decode()
    page = staff.get(f"/review/{video.pk}/").content.decode()
    assert "<video" in page and "Approve and post" in page

    staff.post(f"/review/{video.pk}/action/", {"action": "approve", "caption": "Edited caption!"})
    video.refresh_from_db()
    assert video.status == Video.Status.PUBLISHED
    assert video.caption == "Edited caption!"


def test_reject_with_note_from_web(config, claude, http, staff, web_only):
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    staff.post(f"/review/{video.pk}/action/", {"action": "reject", "note": "Make the hook punchier"})
    video.refresh_from_db()
    assert "Make the hook punchier" in video.feedback
    assert video.revision == 2 and video.status == Video.Status.AWAITING_APPROVAL


def test_make_video_button(config, claude, http, staff, web_only):
    resp = staff.post("/review/new/")
    assert resp.status_code == 302
    assert Video.objects.count() == 1


def test_local_video_is_playable_from_review_page(config, claude, http, staff, web_only, settings):
    settings.PUBLIC_BASE_URL = "https://your-app.up.railway.app"  # placeholder left in .env
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    # Older rows stored a file:// URL; the page must not use it.
    Video.objects.filter(pk=video.pk).update(final_url="file:///app/media/old.mp4")
    page = staff.get(f"/review/{video.pk}/").content.decode()
    src = f"/media/{video.final_key}"
    assert f'src="{src}"' in page

    full = staff.get(src)
    assert full.status_code == 200 and full["Content-Type"] == "video/mp4" and full["Accept-Ranges"] == "bytes"
    size = int(full["Content-Length"])
    part = staff.get(src, HTTP_RANGE="bytes=0-99")
    assert part.status_code == 206 and len(part.content) == 100
    assert part["Content-Range"] == f"bytes 0-99/{size}"
    assert staff.get("/media/../config/settings.py").status_code == 404


def test_media_route_disabled_with_s3(config, staff, settings):
    settings.STORAGE_BACKEND = "s3"
    assert staff.get("/media/final/1-r1.mp4").status_code == 404
