# SPDX-License-Identifier: MPL-2.0
"""Target registry for NBTFoundry simulator."""
from __future__ import annotations

from .base import TargetSpec
from .entrynav2 import ENTRYNAV2_TARGET
from .evo import EVO_TARGET
from .nbt import NBT_TARGET

TARGETS = {
    EVO_TARGET.id: EVO_TARGET,
    NBT_TARGET.id: NBT_TARGET,
    ENTRYNAV2_TARGET.id: ENTRYNAV2_TARGET,
}


def get_target(target_id: str) -> TargetSpec:
    if target_id not in TARGETS:
        valid = ", ".join(sorted(TARGETS))
        raise ValueError(f"Unknown target '{target_id}' (expected one of: {valid})")
    return TARGETS[target_id]
