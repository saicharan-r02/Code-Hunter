"""Exception types shared across the project."""


class GitError(Exception):
    """A user-facing error. The CLI prints it as ``fatal: <message>``."""
