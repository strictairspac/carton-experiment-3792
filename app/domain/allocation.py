from dataclasses import dataclass
from hashlib import sha256


MODES = {"price", "lead", "fill"}


def bucket(salt, *parts):
    key = "\0".join((salt, *parts)).encode("utf-8")
    return int.from_bytes(sha256(key).digest()[:8], "big") % 10000


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer from {low} to {high}")
    return value


def layout(policy, surface):
    surfaces = policy.get("surfaces")
    if not isinstance(surfaces, dict) or surface not in surfaces:
        raise ValueError("unknown quote storefront")
    slots = surfaces[surface]
    if not isinstance(slots, list) or len(slots) > 20:
        raise ValueError("invalid experiment slots")
    limit = 0
    seen = set()
    for slot in slots:
        if not isinstance(slot, list) or len(slot) != 3:
            raise ValueError("use [experiment id, basis points, mode]")
        name, width, mode = slot
        if not isinstance(name, str) or not name or name in seen or mode not in MODES:
            raise ValueError("invalid or duplicate experiment slot")
        limit += integer(width, "allocation", 1, 10000)
        if limit > 10000:
            raise ValueError("overlapping experiment allocations exceed traffic")
        seen.add(name)
    return slots


@dataclass(frozen=True)
class Assignment:
    surface: str
    experiment: str | None = None
    epoch: int | None = None
    arm: str = "baseline"
    mode: str = "price"
    reason: str = "outside_experiment"

    def as_dict(self):
        return vars(self)


def assign(records, actor, surface, policy):
    salt = policy.get("routing_salt")
    if not isinstance(salt, str) or not salt or len(salt) > 100:
        raise ValueError("invalid routing salt")
    allocation = bucket(salt, "surface", surface, actor)
    for experiment, width, mode in layout(policy, surface):
        if allocation >= width:
            allocation -= width
            continue
        state = next((row for row in records if row.get("kind") == "experiment" and row.get("id") == experiment), None)
        if state is None or state.get("surface") != surface or type(state.get("epoch")) is not int:
            return Assignment(surface, reason="invalid_experiment")
        epoch = state["epoch"]
        if state.get("state") != "open":
            return Assignment(surface, experiment, epoch, reason="experiment_halted")
        arm = "variant" if bucket(salt, "arm", surface, experiment, str(epoch), actor) < 5000 else "control"
        return Assignment(surface, experiment, epoch, arm, mode if arm == "variant" else "price", "assigned")
    return Assignment(surface)


def counts(records, experiment, epoch):
    arms = {name: {"accepted": 0, "failed": 0} for name in ("control", "variant")}
    for row in records:
        if (row.get("kind") == "impression" and row["assignment"]["experiment"] == experiment
                and row["assignment"]["epoch"] == epoch and row["assignment"]["arm"] in arms
                and row.get("outcome") in ("accepted", "failed")):
            arms[row["assignment"]["arm"]][row["outcome"]] += 1
    return arms


def breached(arms, policy):
    minimum = integer(policy.get("min_count"), "min_count", 1, 1000)
    ceiling = integer(policy.get("bad_basis_points"), "bad_basis_points", 1, 10000)
    lift = integer(policy.get("bad_lift_basis_points"), "bad_lift_basis_points", 0, 10000)
    variant, control = arms["variant"], arms["control"]
    n_variant, n_control = sum(variant.values()), sum(control.values())
    if min(n_variant, n_control) < minimum:
        return False
    above_ceiling = variant["failed"] * 10000 >= ceiling * n_variant
    excess = (variant["failed"] * n_control - control["failed"] * n_variant) * 10000
    return above_ceiling and excess >= lift * n_control * n_variant
