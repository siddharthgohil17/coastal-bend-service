"""Pure merge rules (no database). Easy to unit test and to explain.

Rules
- New member_id -> insert.
- Incoming event_time newer than the golden record -> its snapshot fields win.
- Incoming event_time older -> stale: snapshot fields are NOT overwritten.
- Same event_time, different content -> conflict: keep what we have, but take
  the safer value for do_not_contact (True wins) so we fail closed.
- Always, whatever the order:
  * deceased_date is sticky: once reported it is never cleared.
  * last_contact_* keeps the newest contact timestamp.
"""

from dataclasses import dataclass, field
from datetime import date, datetime

SNAPSHOT_FIELDS = (
    "first_name",
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "phone",
    "care_manager",
    "risk_level",
    "reported_open_gaps",
    "phone_ok",
    "sms_ok",
    "do_not_contact",
)


@dataclass
class MergeResult:
    decision: str  # insert | update | stale | conflict | unchanged
    values: dict
    changed_fields: list[str] = field(default_factory=list)


def _newest_contact(current: dict, incoming: dict) -> tuple[datetime | None, str | None]:
    cur_at, inc_at = current.get("last_contact_at"), incoming.get("last_contact_at")
    if inc_at is not None and (cur_at is None or inc_at > cur_at):
        return inc_at, incoming.get("last_contact_outcome")
    return cur_at, current.get("last_contact_outcome")


def _sticky_deceased(current: date | None, incoming: date | None) -> date | None:
    if current and incoming:
        return min(current, incoming)
    return current or incoming


def merge_member(existing: dict | None, incoming: dict) -> MergeResult:
    if existing is None:
        return MergeResult("insert", dict(incoming), list(incoming))

    merged = dict(existing)
    if incoming["event_time"] > existing["event_time"]:
        decision = "update"
        for name in SNAPSHOT_FIELDS:
            merged[name] = incoming.get(name)
        merged["event_time"] = incoming["event_time"]
    elif incoming["event_time"] < existing["event_time"]:
        decision = "stale"
    else:
        same = all(existing.get(n) == incoming.get(n) for n in SNAPSHOT_FIELDS)
        decision = "unchanged" if same else "conflict"
        if decision == "conflict" and (
            incoming.get("do_not_contact") is True or incoming.get("do_not_contact") is None
        ):
            merged["do_not_contact"] = incoming.get("do_not_contact")

    merged["deceased_date"] = _sticky_deceased(
        existing.get("deceased_date"), incoming.get("deceased_date")
    )
    merged["last_contact_at"], merged["last_contact_outcome"] = _newest_contact(
        existing, incoming
    )

    changed = [k for k in merged if merged.get(k) != existing.get(k)]
    if decision in ("unchanged", "stale") and changed:
        # Older/same-time record still taught us a sticky fact (death, newer contact).
        decision = f"{decision}+sticky"
    return MergeResult(decision, merged, changed)


def effective_open_gaps(reported: list[str], closed_codes: set[str]) -> list[str]:
    """A gap closed by a matching gap-closing claim stays closed."""
    return [g for g in reported if g not in closed_codes]


# --- possible duplicates (flag only, never merge) ---------------------------

NICKNAMES = {
    "bob": "robert", "rob": "robert", "bobby": "robert",
    "kate": "katherine", "katie": "katherine", "kathy": "katherine",
    "cliff": "clifford", "lupe": "guadalupe", "bill": "william",
    "will": "william", "liz": "elizabeth", "beth": "elizabeth",
    "jim": "james", "jimmy": "james", "mike": "michael", "peggy": "margaret",
    "maggie": "margaret", "tom": "thomas", "dick": "richard", "rick": "richard",
}


def _canonical_first(name: str) -> str:
    n = name.strip().lower()
    return NICKNAMES.get(n, n)


def first_names_compatible(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    ca, cb = _canonical_first(a), _canonical_first(b)
    return ca == cb


def _digits(phone: str | None) -> str:
    return "".join(ch for ch in (phone or "") if ch.isdigit())


def duplicate_key(m: dict) -> tuple | None:
    """Blocking key: last name + birth year + sex + phone. Phone alone never matches."""
    if not (m.get("last_name") and m.get("birth_year") and m.get("sex") and _digits(m.get("phone"))):
        return None
    return (m["last_name"].strip().lower(), m["birth_year"], m["sex"], _digits(m["phone"]))
