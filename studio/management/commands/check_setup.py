from django.core.management.base import BaseCommand

from studio.services.health import run_checks


class Command(BaseCommand):
    help = "Check which keys and services are configured, and ping the ones that are."

    def handle(self, *args, **opts):
        for label, ok, detail in run_checks():
            mark = self.style.SUCCESS("OK  ") if ok else self.style.ERROR("MISS")
            self.stdout.write(f"{mark} {label} {detail}")
