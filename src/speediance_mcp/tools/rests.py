"""Edit rest intervals without rebuilding exercises or guessing resistance presets."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation

from mcp.server.mcpserver.exceptions import ToolError

from .workouts import _row_by_code, _fact_guard


def _ordered(detail):
    return sorted(detail.get("actionLibraryList") or [], key=lambda a: a.get("sort") or 0)


def _rests(action):
    return str(action.get("breakTime2") or action.get("breakTime") or "").split(",")


def _prepare(row, detail, seconds):
    if not detail or not row.get("id") or detail.get("id") != row["id"] or detail.get("code") != row["code"]:
        raise ToolError("Missing or stale template. Reload before editing.")
    if detail.get("totalCapacity") is None or detail.get("name") != row["name"]:
        raise ToolError("Incomplete or renamed template. No changes saved.")
    body = deepcopy(detail)
    actions = _ordered(body)
    if not actions or len(actions) != row.get("actionNum", len(actions)):
        raise ToolError("Missing exercises. No changes saved.")
    changes = []
    for i, action in enumerate(actions[:-1], 1):
        rests = _rests(action)
        counts = str(action.get("setsAndReps") or "").split(",")
        if len(rests) != len(counts) or not all(v.isdigit() for v in rests + counts):
            raise ToolError(f"Exercise {i}: inconsistent set data. No changes saved.")
        if int(rests[-1]) == seconds:
            continue
        changes.append({"exercise": i, "previous": int(rests[-1]), "seconds": seconds})
        for key in ("breakTime", "breakTime2"):
            values = str(action.get(key) or "").split(",") if action.get(key) else rests.copy()
            if len(values) != len(rests):
                raise ToolError(f"Exercise {i}: inconsistent {key}. No changes saved.")
            values[-1] = str(seconds)
            action[key] = ",".join(values)
    return body, changes


def _numbers(csv):
    try:
        values = [Decimal(x) for x in csv.split(",")]
    except (InvalidOperation, AttributeError):
        return []
    return values if all(v.is_finite() for v in values) else []


def _wire(body, unit):
    """Encode only the observed legacy kg format. Verify against the unscaled body."""
    actions = _ordered(body)
    if unit != "kg" or all(a.get("templatePresetId") == 1 for a in actions):
        return body
    out = deepcopy(body)
    scale = Decimal("2.2")
    for a in _ordered(out):
        if (a.get("templatePresetId") != -1 or not a.get("totalWeights")
                or a.get("counterweight2") or not a.get("weights") or a.get("capacity") is None):
            raise ToolError("Unsupported kg template. No changes saved.")
        weights = _numbers(a["weights"])
        if (weights != _numbers(a["totalWeights"]) or len(weights) != len(_rests(a))
                or any(not w.is_finite() or w <= 0 or w != int(w) for w in weights)):
            raise ToolError("Ambiguous kg weights. No changes saved.")
        a["weights"] = a["totalWeights"] = ",".join(format(w * scale, ".1f") for w in weights)
        a["capacity"] = float(Decimal(str(a["capacity"])) * scale)
    out["totalCapacity"] = float(Decimal(str(body["totalCapacity"])) * scale)
    return out


def _check(body, saved):
    if not saved or any(saved.get(k) != body.get(k) for k in ("name", "code", "deviceType")):
        return ["Template missing or identity changed"]
    expected, actual = _ordered(body), _ordered(saved)
    if len(expected) != len(actual):
        return ["Exercise count changed"]
    problems = []
    for i, (a, b) in enumerate(zip(expected, actual), 1):
        if _rests(a) != _rests(b):
            problems.append(f"Exercise {i}: rest")
        for field in ("weights", "totalWeights"):
            if (a.get(field) or b.get(field)) and (not _numbers(a.get(field)) or
                    _numbers(a.get(field)) != _numbers(b.get(field))):
                problems.append(f"Exercise {i}: {field} expected {a[field]}, got {b.get(field)}")
        for key in ("actionLibraryId", "templatePresetId", "setsAndReps", "sportMode",
                    "selectCompletionMethod", "completionMethod", "countType", "firstWeightSource",
                    "leftRight", "level", "counterweight", "counterweight2", "rmRatio", "rmPercent"):
            if a.get(key) != b.get(key):
                problems.append(f"Exercise {i}: {key}")
    return problems


def update_workout_rests(app, template_id: str | int, seconds: int, preview: bool = True) -> dict:
    """Set rest in seconds between exercises only. Preserve all within-exercise rests, modes,
    presets, loads, reps and the final set of the workout. Preview first, then pass preview=false
    to save in place. Check verified after saving. Never retry a mismatch blindly."""
    if type(seconds) is not int or not 0 <= seconds <= 600:
        raise ToolError("Rest must be an integer from 0 to 600 seconds.")
    row = _row_by_code(app, template_id)
    code = row["code"]
    body, changes = _prepare(row, app.api.template(code), seconds)
    result = {"name": row["name"], "code": code, "changes": changes,
              "preview": preview, "saved": False, **_fact_guard(app)}
    wire = _wire(body, app.api.unit) if changes else None
    if preview or not changes:
        return {**result, "verified": not changes}
    if _row_by_code(app, code)["id"] != row["id"]:
        raise ToolError("Template changed during edit. No changes saved.")
    app.api.save_template(wire)
    problems = _check(body, app.api.template(code))
    return {**result, "saved": True, "verified": not problems, "mismatches": problems}
