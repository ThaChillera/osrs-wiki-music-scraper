"""Shared project-specific exceptions."""


class DownloadError(RuntimeError):
    """Raised when audio metadata or files cannot be retrieved safely."""
