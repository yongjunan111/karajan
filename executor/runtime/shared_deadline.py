"""A single existing monotonic deadline; never create a replacement clock."""

import math, time
from lib.resource_budget import BudgetExhausted, validate_budget


class SharedDeadline:
    def __init__(self, hard_deadline, *, stop_reserve, work_deadline=None, clock=time.monotonic):
        if not isinstance(hard_deadline, (int, float)) or not math.isfinite(hard_deadline):
            raise ValueError("Finite original monotonic deadline required")
        if not isinstance(stop_reserve, (int, float)) or not 0 < stop_reserve < hard_deadline:
            raise ValueError("Positive stop reserve required")
        self.hard = float(hard_deadline)
        self.reserve = float(stop_reserve)
        self.work = min(
            self.hard - self.reserve,
            float(work_deadline) if work_deadline is not None else self.hard - self.reserve,
        )
        self.clock = clock

    @classmethod
    def from_ledger(cls, ledger, *, budget):
        b = validate_budget(budget)
        if (
            b["max_seconds"] != ledger.case["max_seconds"]
            or b["max_cli_starts"] != ledger.case["max_cli_starts"]
        ):
            raise ValueError("Budget differs from original admission")
        return cls(ledger.admission["deadline_monotonic"], stop_reserve=b["stop_reserve_seconds"])

    def limit(self, requested):
        remaining = min(self.work - self.clock(), self.hard - self.clock() - self.reserve)
        if remaining <= 0:
            raise BudgetExhausted("work_deadline", self.work, max(self.clock(), self.work))
        return min(float(requested), remaining)

    def binding(self):
        return {
            "hard_deadline_monotonic": self.hard,
            "work_deadline_monotonic": self.work,
            "stop_reserve_seconds": self.reserve,
        }

    def stop_limit(self, requested):
        remaining = self.hard - self.clock()
        if remaining <= 0:
            raise PermissionError("Original hard deadline exhausted; stop remains unproven")
        return min(float(requested), remaining)
