import shutil

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from studio.models import ChannelConfig, ContentTheme
from studio.services.providers import registry


class Command(BaseCommand):
    help = "Check which keys and services are configured, and ping the ones that are."

    def ok(self, label, good, detail=""):
        mark = self.style.SUCCESS("OK  ") if good else self.style.ERROR("MISS")
        self.stdout.write(f"{mark} {label} {detail}")

    def handle(self, *args, **opts):
        config = ChannelConfig.get()
        self.ok("ffmpeg", bool(shutil.which("ffmpeg")))
        self.ok("ANTHROPIC_API_KEY", bool(settings.ANTHROPIC_API_KEY))
        self.ok("ELEVENLABS_API_KEY", bool(settings.ELEVENLABS_API_KEY))
        chain = registry.chain(config.providers)
        self.ok("Video providers", bool(chain), f"(style={config.style}; usable: {[p.name for p in chain]})")
        self.ok("Storage", settings.STORAGE_BACKEND == "local" or bool(settings.S3_BUCKET),
                f"({settings.STORAGE_BACKEND}, public base: {settings.STORAGE_PUBLIC_BASE_URL or 'presigned'})")
        tg = False
        if settings.TELEGRAM_BOT_TOKEN:
            try:
                tg = requests.get(f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/getMe", timeout=10).ok
            except requests.RequestException:
                pass
        self.ok("Telegram bot", tg and bool(settings.TELEGRAM_CHAT_ID))
        ig = False
        if settings.INSTAGRAM_ACCESS_TOKEN and settings.INSTAGRAM_USER_ID:
            try:
                ig = requests.get(f"https://graph.facebook.com/{settings.GRAPH_API_VERSION}/{settings.INSTAGRAM_USER_ID}",
                                  params={"fields": "username", "access_token": settings.INSTAGRAM_ACCESS_TOKEN},
                                  timeout=10).ok
            except requests.RequestException:
                pass
        self.ok("Instagram Graph API", ig or settings.INSTAGRAM_DRY_RUN, "(dry run)" if settings.INSTAGRAM_DRY_RUN else "")
        self.ok("Content themes", ContentTheme.objects.filter(active=True).exists(), "(add some in admin)")
