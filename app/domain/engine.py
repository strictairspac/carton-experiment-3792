from dataclasses import dataclass

from .allocation import assign, integer


@dataclass(frozen=True)
class QuoteRequest:
    board: str
    boxes: int
    days: int
    surface: str

    @classmethod
    def parse(cls, raw):
        board = raw.get("board")
        if not isinstance(board, str) or not board.strip() or len(board) > 20:
            raise ValueError("board is required")
        surface = raw.get("surface", "bulk")
        if not isinstance(surface, str):
            raise ValueError("surface must be text")
        return cls(board.strip().casefold(), integer(raw.get("boxes"), "boxes", 1, 100000),
                   integer(raw.get("days", 21), "days", 0, 90), surface)


def offers(records, request):
    result = []
    malformed = 0
    for row in records:
        if row.get("kind") != "offer" or row.get("board") != request.board or row.get("active") is not True:
            continue
        try:
            pack = integer(row.get("pack"), "pack", 1, 10000)
            price = integer(row.get("price"), "unit cents", 1, 100000000)
            lead = integer(row.get("lead"), "lead days", 0, 90)
        except ValueError:
            malformed += 1
            continue
        if lead > request.days:
            continue
        pallets = -(-request.boxes // pack)
        result.append({"id": row["id"], "pallets": pallets, "box_count": pallets * pack,
                       "surplus": pallets * pack - request.boxes, "total_cents": pallets * price, "lead_days": lead})
    return result, malformed


def evaluate(query, records, policy, context):
    request = QuoteRequest.parse(query)
    assignment = assign(records, context["actor"], request.surface, policy)
    rows, ignored = offers(records, request)
    sort_fields = {"price": ("total_cents", "surplus", "lead_days"),
                   "fill": ("surplus", "total_cents", "lead_days"),
                   "lead": ("lead_days", "total_cents", "surplus")}
    keys = (*sort_fields[assignment.mode], "id")
    rows.sort(key=lambda offer: tuple(offer[key] for key in keys))
    return {"items": rows[:8], "assignment": assignment.as_dict(), "ignored_offers": ignored}
