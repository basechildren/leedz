"""LeadPulse: event-driven rental inquiry processing (FastAPI + Firestore + Pub/Sub)."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("leadpulse")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"
