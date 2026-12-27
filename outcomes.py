"""What one cleaner was worth in one repository, as numbers only.

summarize() reads the records it is given and returns counts, minutes, fixed words and commit hashes of this project.
It opens no file, sends nothing and decides no level: a level changes only in the target's rules file, by its owner.
"""
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
import validate  # noqa: E402

WINDOW = 10  # the last judged findings that count for the goal
MAX_FALSE = 2  # of those, how many may be false
COSTS = ("setup", "triage", "recovery", "upkeep")
SUPPORTING = ("noop", "local_only", "created", "reused")
DISPOSITIONS = SUPPORTING + ("blocked", "failed", "uncertain")


def _name(v):
    return isinstance(v, str) and v != "" and v == v.strip()


def _instant(v):
    try:
        return datetime.fromisoformat(v).tzinfo is not None
    except (TypeError, ValueError):
        return False


def _cut(text):
    """True when fromisoformat, which is silent about it, drops part of a fraction of the time or of its offset."""
    # Zeros after the sixth digit lose nothing. Python 3.11 and 3.12 drop the whole fraction of an offset under a second.
    return (re.search(r"[.,:]\d{6}0*[^0Z+-]", text) is not None
            or re.search(r"[+-][\d:]*[.,]\d*[1-9]\d*$", text) is not None
            and not datetime.fromisoformat(text).utcoffset().microseconds)


def _version(v):
    return isinstance(v, str) and (v == "unknown" or validate.COMMIT.fullmatch(v.removesuffix("-dirty")) is not None)


PAIR = {"cleaner": lambda v: isinstance(v, str) and validate.ID.fullmatch(v),
        "repo": lambda v: isinstance(v, str) and validate.REPO.fullmatch(v)}
OBSERVATION = PAIR | {"case": _name}
JUDGMENT = OBSERVATION | {"ts": _instant, "false": lambda v: isinstance(v, bool)}
MINUTES = PAIR | {"id": _name, "kind": lambda v: isinstance(v, str) and v in ("avoided", *COSTS),
                  "minutes": lambda v: v is None or type(v) is int and v >= 0}
ATTEMPT = PAIR | {"id": _name, "level": lambda v: isinstance(v, str) and v in validate.LEVELS, "version": _version,
                  "disposition": lambda v: isinstance(v, str) and v in DISPOSITIONS,
                  "evidence": lambda v: isinstance(v, bool)}


def _distinct(what, records, checks, key):
    """The records by identity, a repeat once. Raises ValueError, without quoting a value, on a bad or contradictory one."""
    found = {}
    for number, record in enumerate(records, 1):
        if not isinstance(record, dict) or record.keys() != checks.keys():
            raise ValueError(f"{what} {number}: must have exactly the fields {', '.join(checks)}")
        for field, valid in checks.items():
            if not valid(record[field]):
                raise ValueError(f"{what} {number}: {field} is missing or invalid")
        if "ts" in record:  # one instant can be written with many offsets
            if _cut(record["ts"]):
                raise ValueError(f"{what} {number}: ts has a fraction that cannot be kept exactly")
            record = record | {"ts": datetime.fromisoformat(record["ts"])}
        if found.setdefault(key(record), record) != record:
            raise ValueError(f"{what} {number}: contradicts an earlier record with the same identity")
    return found


def _case(record):
    return record["cleaner"], record["repo"], record["case"]


def summarize(cleaner, repo, observations, judgments, minutes, attempts):
    """The summary of one cleaner in one repository. Records of other pairs are checked and left out.

    Each argument after repo is a list of dicts with exactly these fields, besides cleaner and repo:
      observations  case: the owner's opaque id of one finding, the same at every sighting
      judgments     case, ts (ISO 8601 with offset), false (True for a false finding); a later ts revises the case, and the
                    last ten go by each case's latest ts. Microseconds are the limit: a ts with more than six
                    decimals is refused, unless the rest are zeros
      minutes       id, kind (avoided, setup, triage, recovery or upkeep), minutes (None when unknown). A rerun repeats
                    the id. Setup counts once per pair. A kind with no record is unknown: a cost of zero is recorded as 0
      attempts      id (one per slot), level, version, disposition, evidence (as in the ledger)
    The caller picks the period by choosing the records.
    """
    if not (PAIR["cleaner"](cleaner) and PAIR["repo"](repo)):
        raise ValueError("cleaner or repo is missing or invalid")
    sighted = _distinct("observation", observations, OBSERVATION, _case)
    judged = _distinct("judgment", judgments, JUDGMENT, lambda r: (*_case(r), r["ts"]))
    # One setup per pair, whatever its id, so that a second one is a contradiction and not a second cost.
    spent = _distinct("minutes", minutes, MINUTES,
                      lambda r: (r["cleaner"], r["repo"], r["kind"], r["kind"] != "setup" and r["id"]))
    tried = _distinct("attempt", attempts, ATTEMPT, lambda r: (r["cleaner"], r["repo"], r["id"]))
    if any(key[:3] not in sighted for key in judged):
        raise ValueError("a judgment names a case with no observation")

    def mine(records):
        return [record for key, record in records.items() if key[:2] == (cleaner, repo)]

    return {"findings": _findings(mine(sighted), mine(judged)), "minutes": _minutes(mine(spent)),
            "history": _history(mine(tried), repo)}


def _findings(sighted, judged):
    # The latest judgment of a case gives its verdict and its place. Cases judged at one instant keep the input order.
    verdicts = {}
    for record in sorted(judged, key=lambda r: r["ts"]):
        verdicts.pop(record["case"], None)  # a dict keeps the first place of a key that is only assigned again
        verdicts[record["case"]] = record["false"]
    last = list(verdicts.values())[-WINDOW:]
    goal = "insufficient" if len(last) < WINDOW else "met" if sum(last) <= MAX_FALSE else "missed"
    return {"pending": len(sighted) - len(verdicts), "judged": len(verdicts), "false": sum(verdicts.values()),
            "last": {"judged": len(last), "false": sum(last)}, "goal": goal}


def _minutes(spent):
    totals = {}
    for kind in ("avoided", *COSTS):
        values = [record["minutes"] for record in spent if record["kind"] == kind]
        totals[kind] = sum(values) if values and None not in values else None
    saved = None if None in totals.values() else totals["avoided"] - sum(totals[kind] for kind in COSTS)
    result = "unknown" if saved is None else "saving" if saved > 0 else "no saving"
    return totals | {"saved": saved, "result": result}


def _history(tried, repo):
    """Every attempt as workload, and apart from it what can support a higher level. Levels and versions never mix."""
    groups = {}
    for record in tried:
        identified = (record["evidence"] and validate.COMMIT.fullmatch(record["version"]) is not None
                      and not repo.startswith("local/"))
        kind, reason = (("excluded", record["disposition"]) if record["disposition"] not in SUPPORTING
                        else ("supporting", record["disposition"]) if identified else ("excluded", "unidentifiable"))
        group = groups.setdefault((record["level"], record["version"]), {"supporting": Counter(), "excluded": Counter()})
        group[kind][reason] += 1
    return [{"level": level, "version": version, "attempts": sum(map(Counter.total, group.values())),
             "supporting": dict(group["supporting"]), "excluded": dict(group["excluded"])}
            for (level, version), group in groups.items()]
