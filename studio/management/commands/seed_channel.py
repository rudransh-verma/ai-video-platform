from django.core.management.base import BaseCommand

from studio.models import ChannelConfig, ContentTheme

THEMES = [
    ("Mind-blowing science facts", "Physics, biology and space facts most people get wrong."),
    ("History's strangest moments", "Little-known true events with a twist."),
    ("How everyday things work", "The hidden engineering behind ordinary objects."),
    ("Nature's weirdest animals", "Real animals with unbelievable abilities."),
]


class Command(BaseCommand):
    help = "Create default channel settings and a few starter content themes."

    def handle(self, *args, **opts):
        ChannelConfig.get()
        for title, desc in THEMES:
            ContentTheme.objects.get_or_create(title=title, defaults={"description": desc})
        self.stdout.write(self.style.SUCCESS("Channel settings and starter themes ready. Edit them on the Settings page (/settings/)."))
