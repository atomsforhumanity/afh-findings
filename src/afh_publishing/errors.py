"""The one error the tool raises for things a user can fix, with any issues behind it."""

from __future__ import annotations

from afh_publishing.issues import Issue


class PublishingError(Exception):
    """Nothing was published (or changed); `issues` say why when there are several."""

    def __init__(self, message: str, issues: list[Issue] | None = None) -> None:
        super().__init__(message)
        self.issues = issues or []
