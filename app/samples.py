"""Per-household sample sheets.

A sample sheet answers one question for one complete quote version: for each
household in a batch, which paper is the first item on that household's own
quote?  Every household is routed with its own stable identity, so the sticky
experiment assignment is never collapsed onto one operator's identity.

Sheets are immutable and pinned to the generation that produced them.  Signing
is keyed by the sheet content itself, therefore two duty officers retrying the
same sheet concurrently end up with exactly one signed record even when the
live catalog has moved on in the meantime.
"""
from collections import Counter
from datetime import date, timedelta
import re

from app.domain.contracts import FOCUS_PAPER, SAMPLE_REQUEST
from app.domain.engine import QuoteRequest, evaluate
from app.errors import BusinessError, Conflict, Missing
from app.jsoncodec import digest, dump, integer, load
from app import journal, policies, releases


MAX_HOUSEHOLDS = 500
SAMPLE_HOUSEHOLDS = [f"buyer-{index}" for index in range(96)]
_HOUSEHOLD = re.compile(r"^[^\s\x00-\x1f\x7f](?:[^\x00-\x1f\x7f]{0,78}[^\s\x00-\x1f\x7f])?$")
_SHEET = re.compile(r"^sheet-[0-9a-f]{32}$")
_MISSING = object()


def _households(payload):
    raw = payload.get("households", payload.get("buyers", _MISSING))
    if raw is _MISSING:
        count = payload.get("count", payload.get("household_count"))
        if count is None:
            return list(SAMPLE_HOUSEHOLDS)
        count = integer(count, "count", 1, MAX_HOUSEHOLDS)
        prefix = payload.get("prefix", "buyer-")
        if not isinstance(prefix, str) or not prefix or len(prefix) > 40 or any(ord(ch) < 32 for ch in prefix):
            raise BusinessError("prefix must be 1–40 printable characters")
        return [f"{prefix}{index}" for index in range(count)]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_HOUSEHOLDS:
        raise BusinessError(f"households must be a list of 1–{MAX_HOUSEHOLDS} stable IDs")
    seen = set()
    result = []
    for value in raw:
        if not isinstance(value, str) or not _HOUSEHOLD.fullmatch(value):
            raise BusinessError("each household must be a stable ID of 1–80 printable characters")
        if value in seen:
            raise BusinessError("households must be unique")
        seen.add(value)
        result.append(value)
    return result


def _request(payload):
    raw = payload.get("request")
    if raw is None:
        raw = {key: payload[key] for key in ("board", "boxes", "days", "surface") if key in payload}
        if not raw:
            raw = dict(SAMPLE_REQUEST)
    if not isinstance(raw, dict):
        raise BusinessError("request must be an object")
    if "surface" not in raw:
        raw = {**raw, "surface": "showroom"}
    try:
        return QuoteRequest.parse(raw)
    except ValueError as error:
        raise BusinessError(str(error)) from error


def _today(payload):
    raw = payload.get("today")
    if raw is None:
        return date.today()
    if not isinstance(raw, str):
        raise BusinessError("today must be an ISO date")
    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise BusinessError("today must be an ISO date") from error


def _focus(payload):
    raw = payload.get("focus_paper", payload.get("paper", FOCUS_PAPER))
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 80:
        raise BusinessError("focus_paper must be a paper ID")
    return raw.strip()


def _new_price(payload):
    raw = payload.get("new_price")
    if raw is None:
        return None
    return integer(raw, "new_price", 1, 100_000_000)


def parse_definition(payload):
    if not isinstance(payload, dict):
        raise BusinessError("sample sheet definition must be an object")
    request = _request(payload)
    households = _households(payload)
    focus = _focus(payload)
    new_price = _new_price(payload)
    must_ship_today = payload.get("must_ship_today", False)
    if type(must_ship_today) is not bool:
        raise BusinessError("must_ship_today must be boolean")
    return {
        "request": {"board": request.board, "boxes": request.boxes,
                    "days": request.days, "surface": request.surface},
        "households": households,
        "focus_paper": focus,
        "new_price": new_price,
        "must_ship_today": must_ship_today,
        "today": _today(payload),
    }


def _query(definition):
    request = definition["request"]
    return {"board": request["board"], "boxes": request["boxes"],
            "days": request["days"], "surface": request["surface"]}


def _first_choice(rows, policy, definition, household):
    context = {"actor": household, "role": "viewer", "generation": 0}
    result = evaluate(_query(definition), rows, policy, context)
    return result["items"][0] if result["items"] else None, result["assignment"]


def _line(rows, policy, definition, household):
    top, assignment = _first_choice(rows, policy, definition, household)
    line = {"household": household, "sample_copies": 1,
            "paper": top["id"] if top else None,
            "arm": assignment["arm"], "mode": assignment["mode"],
            "reason": assignment["reason"]}
    if top:
        line.update({"pallets": top["pallets"], "box_count": top["box_count"],
                     "surplus": top["surplus"], "total_cents": top["total_cents"],
                     "lead_days": top["lead_days"]})
    return line


def _without_focus(rows, focus):
    return [row for row in rows if not (row.get("kind") == "offer" and row.get("id") == focus)]


def _repriced(rows, focus, price):
    return [{**row, "price": price} if row.get("kind") == "offer" and row.get("id") == focus else row
            for row in rows]


def _risk(rows, policy, definition, focus_lines):
    """How many cut focus pieces could become waste if the mill changes price?

    With an explicit ``new_price`` we re-quote every focus household at that
    price.  Without one we take the worst case used by the sample desk: the
    focus paper stops being the first choice, so every cut piece is at risk.
    """
    focus = definition["focus_paper"]
    price = definition["new_price"]
    rows = _repriced(rows, focus, price) if price is not None else _without_focus(rows, focus)
    replacement = Counter()
    wasted = 0
    for line in focus_lines:
        top, _ = _first_choice(rows, policy, definition, line["household"])
        paper = top["id"] if top else None
        if paper != focus:
            wasted += 1
            replacement[paper or "none"] += 1
    return wasted, dict(replacement)


def _advice(definition, lines, tally, wasted, replacement):
    today = definition["today"]
    focus = definition["focus_paper"]
    focus_count = tally.get(focus, 0)
    cut_now = {
        "ship_day": "today",
        "ship_date": today.isoformat(),
        "pieces": focus_count,
        "usable_if_unchanged": focus_count,
        "wasted_if_repriced": wasted,
    }
    wait = {
        "ship_day": "tomorrow",
        "ship_date": (today + timedelta(days=1)).isoformat(),
        "wait_minutes": 10,
        "pieces_if_unchanged": focus_count,
        "pieces_if_repriced": focus_count - wasted,
        "wasted_if_repriced": 0,
    }
    recommendation = "cut_now" if definition["must_ship_today"] else "wait_for_price"
    reason = ("today's shipment is required" if recommendation == "cut_now"
              else "a ten-minute wait avoids cutting pieces that cannot be transferred")
    return {
        "focus_paper": focus,
        "households": len(lines),
        "focus_first_choices": focus_count,
        "potential_waste": wasted,
        "replacement_if_repriced": replacement,
        "cut_now": cut_now,
        "wait_for_price": wait,
        "recommendation": recommendation,
        "reason": reason,
    }


def build(rows, policy, definition, generation, revision, snapshot):
    lines = [_line(rows, policy, definition, household) for household in definition["households"]]
    tally = Counter(line["paper"] if line["paper"] is not None else "none" for line in lines)
    focus_lines = [line for line in lines if line["paper"] == definition["focus_paper"]]
    wasted, replacement = _risk(rows, policy, definition, focus_lines)
    advice = _advice(definition, lines, tally, wasted, replacement)
    identity = digest({
        "generation": generation, "revision": revision, "snapshot": snapshot,
        "request": definition["request"], "households": sorted(definition["households"]),
        "focus_paper": definition["focus_paper"], "new_price": definition["new_price"],
    })
    return {
        "sheet_id": "sheet-" + identity[:32],
        "generation": generation,
        "revision": revision,
        "snapshot": snapshot,
        "request": definition["request"],
        "focus_paper": definition["focus_paper"],
        "household_count": len(lines),
        "lines": lines,
        "papers": {line["household"]: line["paper"] for line in lines},
        "tally": dict(tally),
        "focus_count": tally.get(definition["focus_paper"], 0),
        "ct50_samples": tally.get("CT-50", 0),
        "advice": advice,
    }


def _release(db, payload):
    generation = payload.get("generation", payload.get("expected_generation"))
    if generation is None:
        current = releases.active(db)
        if current is None:
            raise Missing("Publish a catalog before preparing a sample sheet")
        return current
    generation = integer(generation, "generation", 1)
    return releases.get_release(db, generation)


def _materialized(db, release):
    rows = releases.materialized(db, release["generation"])
    if not rows:
        raise Conflict("Pinned quote version has no records")
    return [body for _, _, body in rows]


def _persist(db, sheet, definition):
    """Record a preview as a pending sheet.

    One pinned quote version maps to one sheet ID. Re-previewing it is a no-op
    except that an unsigned sheet refreshes its advice, which can depend on the
    day and on whether today's shipment is required. A signed sheet keeps the
    advice it was signed with.
    """
    db.execute(
        "INSERT OR IGNORE INTO sample_sheets"
        "(sheet_id,generation,revision,snapshot,request,households,lines,tally,advice) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (sheet["sheet_id"], sheet["generation"], sheet["revision"], sheet["snapshot"],
         dump(sheet["request"]), dump(definition["households"]), dump(sheet["lines"]),
         dump(sheet["tally"]), dump(sheet["advice"])),
    )
    db.execute(
        "UPDATE sample_sheets SET advice=? WHERE sheet_id=? AND signed_by IS NULL",
        (dump(sheet["advice"]), sheet["sheet_id"]),
    )
    return sheet


def preview(db, payload):
    release = _release(db, payload)
    definition = parse_definition(payload)
    rows = _materialized(db, release)
    policy = policies.get(db, release["revision"])
    sheet = build(rows, policy, definition, release["generation"],
                  release["revision"], release["checksum"])
    _persist(db, sheet, definition)
    row = db.execute("SELECT * FROM sample_sheets WHERE sheet_id=?", (sheet["sheet_id"],)).fetchone()
    return _stored(row)


def _stored(row):
    lines = load(row["lines"])
    tally = load(row["tally"])
    advice = load(row["advice"])
    focus = advice["focus_paper"]
    return {
        "sheet_id": row["sheet_id"],
        "generation": row["generation"],
        "revision": row["revision"],
        "snapshot": row["snapshot"],
        "request": load(row["request"]),
        "households": load(row["households"]),
        "household_count": len(lines),
        "lines": lines,
        "papers": {line["household"]: line["paper"] for line in lines},
        "tally": tally,
        "focus_count": tally.get(focus, 0),
        "ct50_samples": tally.get("CT-50", 0),
        "advice": advice,
        "signed": row["signed_by"] is not None,
        "signed_by": row["signed_by"],
        "signed_at": row["signed_at"],
        "recorded": True,
    }


_DEFINITION_KEYS = frozenset({"households", "buyers", "count", "household_count", "request",
                              "board", "boxes", "focus_paper", "paper", "new_price",
                              "must_ship_today", "today"})


def _sign_row(db, actor, sheet_id):
    """First-writer-wins transition to signed; returns (stored, changed)."""
    changed = db.execute(
        "UPDATE sample_sheets SET signed_by=?, signed_at=CURRENT_TIMESTAMP "
        "WHERE sheet_id=? AND signed_by IS NULL", (actor, sheet_id)).rowcount == 1
    row = db.execute("SELECT * FROM sample_sheets WHERE sheet_id=?", (sheet_id,)).fetchone()
    if row is None:  # pragma: no cover - callers persist or verify the row first
        raise Conflict("Sample sheet could not be recorded")
    stored = _stored(row)
    stored["recorded"] = changed
    if changed:
        journal.append(db, actor, "sign_sample_sheet", stored["generation"],
                       {"sheet_id": stored["sheet_id"], "focus_paper": stored["advice"]["focus_paper"],
                        "focus_count": stored["tally"].get(stored["advice"]["focus_paper"], 0),
                        "households": len(stored["lines"])})
    return stored


def sign(db, actor, payload):
    """Sign one version-pinned sample sheet.

    The sheet ID is derived from the pinned quote version and the definition, so
    it keeps pointing at the same version even when the live catalog has moved on.
    Signing is a compare-and-set on ``signed_by IS NULL``: concurrent retries read
    the same row and exactly one transition is recorded.
    """
    sheet_id = payload.get("sheet_id")
    if sheet_id is not None and not (isinstance(sheet_id, str) and _SHEET.fullmatch(sheet_id)):
        raise BusinessError("sheet_id must be a sample-sheet ID")
    if sheet_id is None or any(key in payload for key in _DEFINITION_KEYS):
        release = _release(db, payload)
        definition = parse_definition(payload)
        sheet = build(_materialized(db, release), policies.get(db, release["revision"]),
                      definition, release["generation"], release["revision"], release["checksum"])
        if sheet_id is not None and sheet_id != sheet["sheet_id"]:
            raise Conflict("Sample sheet no longer matches its pinned quote version")
        _persist(db, sheet, definition)
        sheet_id = sheet["sheet_id"]
    row = db.execute("SELECT sheet_id FROM sample_sheets WHERE sheet_id=?", (sheet_id,)).fetchone()
    if row is None:
        raise Missing("Sample sheet does not exist")
    return _sign_row(db, actor, sheet_id)


def get(db, sheet_id):
    if not isinstance(sheet_id, str) or not _SHEET.fullmatch(sheet_id):
        raise BusinessError("sheet_id must be a sample-sheet ID")
    row = db.execute("SELECT * FROM sample_sheets WHERE sheet_id=?", (sheet_id,)).fetchone()
    if row is None:
        raise Missing("Sample sheet does not exist")
    return _stored(row)


def recent(db, limit=20):
    limit = integer(limit, "limit", 1, 100)
    return [_stored(row) for row in db.execute(
        "SELECT * FROM sample_sheets ORDER BY rowid DESC LIMIT ?", (limit,))]
