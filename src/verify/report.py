"""Shared result types for the verification modules."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Failure:
    kind: str                 # verbatim | coverage | provenance | oracle | prose_token | prose_number | prose_provenance
    field_path: str
    expected: str
    found: str
    chunk: str = ""
    sentence: str | None = None


@dataclass
class VerifyReport:
    checks_run: int = 0
    failures: list[Failure] = field(default_factory=list)
    log: list[tuple[str, bool]] = field(default_factory=list)  # (field_path, ok) for every check

    @property
    def passed(self) -> bool:
        return not self.failures

    def check(self, ok: bool, kind: str, path: str, expected: str, found: str, chunk: str = "", sentence: str | None = None) -> bool:
        self.checks_run += 1
        self.log.append((path, ok))
        if not ok:
            self.failures.append(Failure(kind, path, expected, found, chunk, sentence))
        return ok

    def merge(self, other: VerifyReport) -> VerifyReport:
        self.checks_run += other.checks_run
        self.failures += other.failures
        self.log += other.log
        return self

    def to_dict(self) -> dict:
        return {"passed": self.passed, "checks_run": self.checks_run, "failures": [asdict(f) for f in self.failures]}
