from typing import Optional


class YouTubeError(Exception):
    """YouTube or Google refused a request. Not worth retrying unless a subclass says so."""

    def __init__(self, message: str, status: Optional[int] = None, reason: Optional[str] = None) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class TransientError(YouTubeError):
    """A network problem or a server-side error; the same request may work later."""


class QuotaExceeded(YouTubeError):
    """The API project's daily quota, or the channel's upload limit, is used up."""


class SignInRequired(YouTubeError):
    """Google no longer accepts the stored sign-in; someone has to sign in again."""


class SessionExpired(YouTubeError):
    """The resumable upload session is gone; the upload has to start again."""


class PlaylistNotFound(YouTubeError):
    """The playlist does not exist (any more)."""
