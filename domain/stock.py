"""取芯备料配对与领料占用."""
import json

from domain import bore, core
from runtime.errors import BusinessError

# 本班计划内的试验: 岩性 -> (试验, 需要留足的厘米数)
ASSAYS = {
    "shale": ("lamination", 77),
    "sandstone": ("permeability", 77),
}


def expected_hundredths(slab):
    """照片段登记的预计长度, 以百分之一厘米计."""
    return (slab["bottom_cm"] - slab["top_cm"]) * slab["recovery"]


def pair_key(first_id, second_id):
    return json.dumps([first_id, second_id], ensure_ascii=False, separators=(",", ":"))


def allocate(first, second):
    """整厘米额度: 每对总量对得上登记量, 段号小的段零头向上取整."""
    total = (first["hundredths"] + second["hundredths"]) // 100
    quota = first["hundredths"] // 100 + (1 if first["hundredths"] % 100 else 0)
    return {"first": first, "second": second, "first_quota": quota,
            "second_quota": total - quota, "total": total}


def derive(conn, bore_id):
    """同孔照片段按段号排序, 预计长度互补成整厘米的两段配成一对."""
    rows = conn.execute(
        'SELECT * FROM core_slabs WHERE "bore"=? ORDER BY record_id', (bore_id,),
    ).fetchall()
    waiting, pairs = [], []
    for row in rows:
        slab = dict(row)
        slab["hundredths"] = expected_hundredths(slab)
        match = next((index for index, candidate in enumerate(waiting)
                      if (candidate["hundredths"] + slab["hundredths"]) % 100 == 0), None)
        if match is None:
            waiting.append(slab)
        else:
            pairs.append(allocate(waiting.pop(match), slab))
    return pairs, waiting


def segment_view(slab, quota):
    test, required = ASSAYS.get(slab["rock"], (None, None))
    return {
        "record_id": slab["record_id"],
        "rock": slab["rock"],
        "expected_cm": slab["hundredths"] / 100,
        "quota_cm": quota,
        "test": test,
        "test_ready": test is not None and quota >= required,
    }


def claim_view(row):
    return {
        "shift": row["shift"],
        "allocations": [
            {"record_id": row["first_segment"], "quota_cm": row["first_quota"]},
            {"record_id": row["second_segment"], "quota_cm": row["second_quota"]},
        ],
        "revision": row["revision"],
        "claimed_at": row["claimed_at"],
    }


def receipt(row):
    return {
        "pair_key": row["pair_key"],
        "bore": row["bore"],
        "shift": row["shift"],
        "allocations": claim_view(row)["allocations"],
        "total_cm": row["first_quota"] + row["second_quota"],
        "revision": row["revision"],
        "claimed_at": row["claimed_at"],
    }


def plan(conn, body, role):
    slab = core.get(conn, body.get("record_id"))
    hole = bore.get(conn, slab["bore"])
    pairs, unpaired = derive(conn, slab["bore"])
    claims = {row["pair_key"]: row for row in conn.execute(
        'SELECT * FROM core_stock_claims WHERE "bore"=?', (slab["bore"],),
    ).fetchall()}
    items, segment_pair = [], None
    for number, pair in enumerate(pairs, start=1):
        key = pair_key(pair["first"]["record_id"], pair["second"]["record_id"])
        if slab["record_id"] in (pair["first"]["record_id"], pair["second"]["record_id"]):
            segment_pair = number
        segments = [segment_view(pair["first"], pair["first_quota"]),
                    segment_view(pair["second"], pair["second_quota"])]
        ready = [view["test"] for view in segments if view["test_ready"]]
        planned = [view["test"] for view in segments if view["test"] is not None]
        claim = claims.get(key)
        items.append({
            "pair": number,
            "pair_key": key,
            "total_cm": pair["total"],
            "segments": segments,
            "ready_tests": ready,
            "deferred_tests": [test for test in planned if test not in ready],
            "claim": claim_view(dict(claim)) if claim else None,
        })
    return {
        "bore": hole["record_id"],
        "bore_revision": hole["revision"],
        "bore_condition": hole["condition"],
        "claims_paused": hole["condition"] != "charted",
        "segment": slab["record_id"],
        "segment_pair": segment_pair,
        "planned_quota_cm": sum(pair["total"] for pair in pairs),
        "pairs": items,
        "unpaired": [item["record_id"] for item in unpaired],
    }


def claim(conn, body, role):
    segments = body.get("segments")
    if (type(segments) is not list or len(segments) != 2
            or any(type(item) is not str or not item for item in segments)
            or segments[0] == segments[1]):
        raise BusinessError("segments must name the two paired slabs", 400, code="input")
    shift = body.get("shift")
    if type(shift) is not str or not 2 <= len(shift.strip()) <= 24:
        raise BusinessError("shift length outside 2–24", 400, code="input")
    shift = shift.strip()
    first, second = (core.get(conn, record_id) for record_id in sorted(segments))
    if first["bore"] != second["bore"]:
        raise BusinessError("Paired slabs must come from the same bore", 422, code="pairing")
    key = pair_key(first["record_id"], second["record_id"])
    previous = conn.execute(
        "SELECT * FROM core_stock_claims WHERE pair_key=?", (key,),
    ).fetchone()
    if previous:
        if previous["shift"] == shift:
            return receipt(dict(previous))
        raise BusinessError("This pair is already claimed by another shift", code="claimed")
    hole = bore.get(conn, first["bore"])
    if hole["condition"] != "charted":
        raise BusinessError("Bore identity is uncertain; new claims are paused", 422, code="isolation")
    pairs, _ = derive(conn, first["bore"])
    match = next((pair for pair in pairs
                  if pair["first"]["record_id"] == first["record_id"]
                  and pair["second"]["record_id"] == second["record_id"]), None)
    if match is None:
        raise BusinessError("These slabs do not form a stocking pair", 422, code="pairing")
    conn.execute(
        'INSERT INTO core_stock_claims ("pair_key", "bore", "first_segment", "second_segment", "first_quota", "second_quota", "shift") VALUES (?, ?, ?, ?, ?, ?, ?)',
        (key, first["bore"], first["record_id"], second["record_id"],
         match["first_quota"], match["second_quota"], shift),
    )
    row = conn.execute(
        "SELECT * FROM core_stock_claims WHERE pair_key=?", (key,),
    ).fetchone()
    return receipt(dict(row))
