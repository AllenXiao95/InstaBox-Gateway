"""Read-only usage. Keep rated workspace charges separate from machine list prices."""
import math
import re
from datetime import datetime, timedelta

from .errors import GatewayError
from .gateway import fields, identifier, public_fields, require, text

COST = ("machines freeMachines freeSandboxHours running snapshots billableDiskGiB allocatedDiskGiB "
        "creditsUSD creditsUsedUSD vcpuHours memGiBHours storageGiBHours egressGiB runtimeUSD "
        "vcpuUSD memUSD storageUSD egressUSD costUSD allowanceUSD creditRemainingUSD overageUSD "
        "remainingUSD includedDiskGiB usageCreditsUSD chargedUSD gpuUSD macosUSD extraStarts extraStartsUSD")
STARTS = ("extraStartUSD nextStartUSD extraDay extraDayUSD extraMonth extraMonthUSD "
          "extraDayCapUSD startsMonth")
MACHINE = "runningSeconds vcpuSeconds memGiBSeconds computeUSD diskGiBSeconds diskUSD egressBytes egressUSD"
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                       r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})")


def _values(data, numbers, labels=""):
    """Preserve exact decimal strings and zeros. Missing amounts must never become zero."""
    row = {}
    for key, val in public_fields(data, numbers).items():
        if (type(val) is int or type(val) is float and math.isfinite(val) or
                isinstance(val, str) and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", val)):
            row[key] = val
    for key, val in public_fields(data, labels).items():
        if key in ("charge", "calendar", "free", "enforced", "unlimited"):
            valid = type(val) is bool
        elif key in ("type", "model", "pool", "window", "name", "id", "tier", "kind", "extraStarts"):
            valid = isinstance(val, str) and re.fullmatch(r"[a-zA-Z0-9 ._()-]{1,128}", val)
        else:
            valid = isinstance(val, str) and TIMESTAMP.fullmatch(val)
        if valid:
            row[key] = val
    return row


def _rows(data, key, numbers, labels):
    items = data.get(key)
    if items is None and key != "machines":
        return []
    require(isinstance(items, list) and all(isinstance(x, dict) for x in items), "invalid_usage", 502)
    return [_values(x, numbers, labels) for x in items]


def _window(q):
    query = {}
    for k in ("limit", "offset"):
        if k in q:
            require(re.fullmatch(r"[0-9]{1,9}", text(q[k])) and (k == "offset" or int(q[k]) > 0))
            query[k] = int(q[k])
    dates = {}
    for k in ("from", "to"):
        if k in q:
            require(TIMESTAMP.fullmatch(text(q[k], 48)))
            try:
                dates[k] = datetime.fromisoformat(q[k].replace("Z", "+00:00"))
            except ValueError:
                raise GatewayError("invalid_request") from None
            query[k] = q[k]
    if len(dates) == 2:
        require(timedelta() < dates["to"] - dates["from"] <= timedelta(days=366))
    return query


def usage(g, q, machines=False):
    fields(q, ("accountId", "from", "to", "limit", "offset") if machines else ("accountId",))
    ctx = g.context(identifier(q.get("accountId"), "a_"))
    _, data = g._call(ctx, "GET", "/v1/usage/machines" if machines else "/v1/usage", query=_window(q))
    with g.lock:
        g._current(ctx)
    org = data.get("org") or {}
    require(isinstance(org, dict) and (not ctx.org or org.get("id", ctx.org) == ctx.org), "identity_mismatch", 409)
    if machines:
        page = _values(data, "total", "from to")
        require("machines" in data and type(page.get("total")) is int and page["total"] >= 0, "invalid_usage", 502)
        rows = _rows(data, "machines", MACHINE, "id name free deletedAt")
        require(all(re.fullmatch(r"m_[a-zA-Z0-9_-]{1,96}", r.get("id", "")) for r in rows), "invalid_usage", 502)
        return dict(page, machines=rows)
    result = _values(data, "machines snapshots allocatedDiskGiB")
    result["limits"] = _values(data.get("limits"), "maxMachines maxSnapshots maxStoredGiB")
    result["org"] = _values(org, "", "tier kind")
    raw = data.get("cost") or {}
    require(isinstance(raw, dict), "invalid_usage", 502)
    cost = _values(raw, COST, "periodStart periodEnd ratedUntil creditsExpireAt")
    cost["gpu"] = _rows(raw, "gpu", "gpuHours hourUSD usd", "type model")
    cost["macos"] = _rows(raw, "macos", "macHours hourUSD usd", "pool")
    starts = raw.get("starts") or {}
    require(isinstance(starts, dict), "invalid_usage", 502)
    cost["starts"] = _values(starts, STARTS, "extraStarts enforced unlimited")
    cost["starts"]["windows"] = _rows(starts, "windows", "included used max", "window charge freesAt calendar")
    return dict(result, cost=cost)
