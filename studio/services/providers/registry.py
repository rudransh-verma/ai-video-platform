from .base import ProviderNotConfigured
from .fake import FakeProvider
from .kling import KlingProvider
from .luma import LumaProvider
from .pexels import PexelsProvider
from .pixabay import PixabayProvider
from .runway import RunwayProvider
from .veo import VeoProvider

PROVIDERS = {p.name: p for p in (VeoProvider, RunwayProvider, LumaProvider, KlingProvider, PexelsProvider, PixabayProvider,
                                         FakeProvider)}


def get(name: str):
    if name not in PROVIDERS:
        raise ProviderNotConfigured(f"Unknown provider '{name}'")
    return PROVIDERS[name]()


def chain(names: list[str]):
    """Configured providers in the order given."""
    return [get(n) for n in names if n in PROVIDERS and get(n).is_configured()]
