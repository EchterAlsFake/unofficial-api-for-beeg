from base_api.modules.errors import (
    AccessDeniedError,
    BotDetection,
    DownloadFailed,
    LoginFailed,
    NetworkError,
    NotFound,
    ProxyError,
    UnknownNetworkError,
)


class AuthenticationError(AccessDeniedError, LoginFailed):
    """A Beeg account session is missing, invalid, expired, or denied."""


__all__ = [
    "AuthenticationError",
    "BotDetection",
    "DownloadFailed",
    "NetworkError",
    "NotFound",
    "ProxyError",
    "UnknownNetworkError",
]
