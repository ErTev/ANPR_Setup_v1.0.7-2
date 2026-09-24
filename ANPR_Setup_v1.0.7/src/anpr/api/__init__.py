"""HTTP API surface."""

# Web panelinin ve dış istemcilerin kullandığı HTTP katmanını paketler.

from anpr.api.app import create_app

__all__ = ["create_app"]
