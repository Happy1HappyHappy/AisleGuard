"""Service-level errors, mapped to HTTP status codes in main.py."""

from .maps_object import NotFound  # 404  (re-exported)


class BadRequest(Exception):
    """400: the request is valid JSON but cannot be carried out."""


class Conflict(Exception):
    """409: e.g. another patrol run is still active."""


class Unavailable(Exception):
    """503: the robot (rosbridge) is not connected."""


__all__ = ["NotFound", "BadRequest", "Conflict", "Unavailable"]
