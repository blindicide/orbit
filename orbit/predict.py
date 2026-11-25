"""Shadow direction prediction for committed x86 conditional branches."""

from dataclasses import dataclass


@dataclass
class BranchSite:
    counter: int = 1  # 0..3, initially weakly not taken.
    branches: int = 0
    taken: int = 0
    static_misses: int = 0
    two_bit_misses: int = 0

    def observe(self, taken, backward):
        # Score both guesses using only the state from previous executions.
        self.static_misses += backward != taken
        self.two_bit_misses += (self.counter >= 2) != taken
        self.counter = min(3, self.counter + 1) if taken else max(0, self.counter - 1)
        self.branches += 1
        self.taken += taken


class BranchProfile:
    def __init__(self):
        self.sites = {}
        self.ambiguous = 0

    def executed(self, branch, next_ip):
        if branch.target == branch.end:
            # The successor alone cannot reveal which direction was taken.
            self.ambiguous += 1
            return
        site = self.sites.get(branch.ip)
        if site is None:
            site = self.sites[branch.ip] = BranchSite()
        site.observe(next_ip == branch.target, branch.target <= branch.ip)

    def report(self):
        fields = ("branches", "taken", "static_misses", "two_bit_misses")
        rows = [{"ip": ip, **{key: getattr(site, key) for key in fields}}
                for ip, site in sorted(self.sites.items())]
        return {**{key: sum(row[key] for row in rows) for key in fields},
                "ambiguous": self.ambiguous, "sites": rows}
