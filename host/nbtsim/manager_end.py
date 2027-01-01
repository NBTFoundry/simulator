# SPDX-License-Identifier: MPL-2.0
"""The manager that ended by itself during a check. The sweep recorded its log and looked at the
applications alone: six release checks passed (0.55.1 to 0.57.0) with fifteen crash reports of the
manager in them, as in cars then."""
from __future__ import annotations

import re

# Lines of the launcher, the GUI and the plugin, never written by a manager that runs as it should.
# Not "worker terminated by signal 15" nor "told to stop": the sweep ends it so.
ENDED = re.compile(r"heartbeat or lease lost|manager GUI not ready within|manager GUI exited with (?:status [1-9]|signal)"
                   r"|worker channel lost|crash report manager: |did not return within \d+ ms; the GUI ends")
STAMP = re.compile(r"^\d+\.\d+ ")


def ends(log: str) -> list[str]:
    """The lines that say so, each kind once, without their time."""
    found = (STAMP.sub("", line).strip() for line in log.splitlines() if ENDED.search(line))
    return list(dict.fromkeys(re.sub(r"\[\d+\]", "", line) for line in found))


class Watch:
    """What the manager's log says after each step. `log_end` and `log_since` read it (drive.py)."""

    def __init__(self, log_end, log_since):
        self.log_end, self.log_since = log_end, log_since
        self.last, self.found = "", []

    def start(self) -> None:
        self.last = self.log_end()

    def after(self, step: str, known: bool = False) -> None:
        """`known`: a listed problem of this release, which the step has shown already."""
        said = ends(self.log_since(self.last))
        self.last = self.log_end()
        if said and not known:
            self.found.append(f"{step}: {'; '.join(said)}"[:300])
            print(f"  the manager ended by itself, {self.found[-1]}", flush=True)

    def verdict(self) -> str:
        return f"manager: FAILED, it ended by itself ({' | '.join(self.found)})" if self.found else \
            "manager: OK, never ended by itself"
