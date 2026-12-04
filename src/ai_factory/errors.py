"""The error aif reports as itself: a message, and what to do about it."""


class AifError(Exception):
    """Something aif can't do, and the fix, when there is one. The command line
    prints both and exits 1."""

    def __init__(self, message: str, fix: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.fix = fix
