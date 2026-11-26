from django.core.management.base import BaseCommand

from studio import tasks


class Command(BaseCommand):
    help = "Start a new video right now (it goes through the normal pipeline and approval)."

    def add_arguments(self, parser):
        parser.add_argument("--theme", type=int, help="ContentTheme id to use")

    def handle(self, *args, **opts):
        video = tasks.start_video(theme_id=opts.get("theme"))
        self.stdout.write(self.style.SUCCESS(f"Started video #{video.pk}"))
