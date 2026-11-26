from django.conf import settings

from studio.conf import cfg
from django.core.management.base import BaseCommand, CommandError

from studio.services import telegram


class Command(BaseCommand):
    help = "Point your Telegram bot at this deployment (needs PUBLIC_BASE_URL)."

    def handle(self, *args, **opts):
        if not settings.PUBLIC_BASE_URL.startswith("https://"):
            raise CommandError("Set PUBLIC_BASE_URL to this app's https URL first.")
        url = f"{settings.PUBLIC_BASE_URL}/telegram/webhook/{cfg.TELEGRAM_WEBHOOK_SECRET}/"
        telegram.set_webhook(url)
        self.stdout.write(self.style.SUCCESS("Webhook set. Send /help to your bot to test it."))
