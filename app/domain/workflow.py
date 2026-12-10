from hashlib import sha256
import json
import re

from .allocation import breached, counts
from .engine import evaluate


REQUEST_ID = re.compile(r"[a-zA-Z0-9_-]{1,48}")


def row_for(rows, key, kind):
    row = next((row for row in rows if row.get("id") == key and row.get("kind") == kind), None)
    if row is None:
        raise ValueError(f"unknown {kind}")
    return row


def store(payload, records, policy, context):
    request = payload.get("request")
    key = payload.get("request_id")
    if not isinstance(key, str) or not REQUEST_ID.fullmatch(key) or not isinstance(request, dict):
        raise ValueError("a valid request and stable request_id are required")
    identity = json.dumps([context["actor"], key], separators=(",", ":"), ensure_ascii=False)
    token = "impression-" + sha256(identity.encode()).hexdigest()[:32]
    prior = next((row for row in records if row["id"] == token), None)
    if prior is not None and prior["request"] != request:
        raise ValueError("request_id already belongs to different quote inputs")
    if prior is None:
        ranked = evaluate(request, records, policy, context)
        if not ranked["items"]:
            raise ValueError("cannot expose an empty quote list")
        prior = {"id": token, "kind": "impression", "request": request, "actor": context["actor"],
                 "generation": context["generation"], "assignment": ranked["assignment"],
                 "offers": [row["id"] for row in ranked["items"]]}
        changes = [prior]
    else:
        changes = []
    return {"changes": changes, "response": {"impression": token, "generation": prior["generation"],
                                              "assignment": prior["assignment"], "offers": prior["offers"]}}


def receipt(payload, records, policy):
    impression = row_for(records, payload.get("impression"), "impression")
    offer, outcome = payload.get("offer"), payload.get("outcome")
    if offer not in impression["offers"] or outcome not in ("accepted", "failed"):
        raise ValueError("a receipt must refer to an offered paper size and a final outcome")
    if impression.get("outcome") is not None:
        if (impression["outcome"], impression["selected"]) != (outcome, offer):
            raise ValueError("a terminal receipt cannot be changed")
        return {"response": {"recorded": False, "impression": impression["id"]}}
    saved = {**impression, "outcome": outcome, "selected": offer}
    changes = [saved]
    assigned = impression["assignment"]
    response = {"recorded": True, "impression": impression["id"], "cutoff": False}
    if assigned["arm"] == "baseline":
        return {"changes": changes, "response": response}
    group = row_for(records, assigned["experiment"], "experiment")
    if assigned["epoch"] != group["epoch"] or group["state"] != "open":
        return {"changes": changes, "response": {**response, "guardrail_updated": False}}
    updated = (saved if row["id"] == saved["id"] else row for row in records)
    arms = counts(updated, group["id"], group["epoch"])
    response["guardrail_updated"] = True
    response["counts"] = arms
    if breached(arms, policy):
        changes.append({**group, "state": "halted", "reason": "quote_failure_guardrail"})
        response["cutoff"] = True
    return {"changes": changes, "response": response}


def apply(command, payload, records, policy, context):
    if command == "store_impression":
        return store(payload, records, policy, context)
    if command == "accept_quote_receipt":
        return receipt(payload, records, policy)
    experiment = row_for(records, payload.get("experiment"), "experiment")
    if command == "experiment_status":
        return {"response": {"experiment": experiment["id"], "state": experiment["state"],
                             "epoch": experiment["epoch"],
                             "counts": counts(records, experiment["id"], experiment["epoch"])}}
    if command == "halt_experiment":
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 160:
            raise ValueError("a cutoff reason is required")
        changes = [] if experiment["state"] == "halted" else [{**experiment, "state": "halted", "reason": reason.strip()}]
        return {"changes": changes, "response": {"experiment": experiment["id"], "state": "halted"}}
    raise ValueError("unknown experiment operation")
