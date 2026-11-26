from django.core.management.base import BaseCommand

from studio.services import telegram
from studio.telegram_bot import handle_update


class Command(BaseCommand):
    help = "Local development: receive Telegram updates by polling instead of a webhook."

    def handle(self, *args, **opts):
        telegram.call("deleteWebhook", {})
        self.stdout.write("Polling Telegram. Ctrl+C to stop.")
        offset = None
        while True:
            for update in telegram.get_updates(offset):
                offset = update["update_id"] + 1
                try:
                    handle_update(update)
                except Exception as e:  # noqa: BLE001
                    self.stderr.write(f"update failed: {e}")
