"""What the filter decided about one email, and why."""

from dataclasses import dataclass
from enum import StrEnum


class Verdict(StrEnum):
    KEEP = "keep"
    FILTER = "filter"
    UNSURE = "unsure"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str

    @property
    def leaves_inbox(self) -> bool:
        """Only a definite FILTER moves an email. Anything else stays in the inbox."""
        return self.verdict is Verdict.FILTER
