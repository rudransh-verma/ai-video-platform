"""Credit caps. Every paid call records a CostEntry; before paid work we check both caps."""
from decimal import Decimal

from studio.models import ChannelConfig, CostEntry


class BudgetExceeded(Exception):
    pass


def record(video, service: str, amount, description: str = ""):
    return CostEntry.objects.create(
        video=video, service=service, amount_usd=Decimal(str(round(float(amount), 4))), description=description[:300]
    )


def check(video, upcoming=0.0):
    """Raise BudgetExceeded if spending `upcoming` more would break the per-video or weekly cap."""
    config = ChannelConfig.get()
    upcoming = Decimal(str(upcoming))
    if video is not None and video.spent_usd + upcoming > config.per_video_cap_usd:
        raise BudgetExceeded(
            f"Video #{video.pk} would exceed its ${config.per_video_cap_usd} cap "
            f"(spent ${video.spent_usd:.2f}, next step ~${upcoming:.2f})."
        )
    weekly = CostEntry.spent_last_7_days()
    if weekly + upcoming > config.weekly_cap_usd:
        raise BudgetExceeded(
            f"Weekly cap ${config.weekly_cap_usd} reached (spent ${weekly:.2f} in the last 7 days)."
        )
