"""What one cleaner was worth in one repository, as numbers only.

summarize() reads the records it is given and returns counts, minutes, fixed words and commit hashes of this project.
It opens no file, sends nothing and decides no level: a level changes only in the target's rules file, by its owner.
"""
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "schema"))
import validate  # noqa: E402

WINDOW = 10  # the last judged findings that count for the goal
MAX_FALSE = 2  # of those, how many may be false
COSTS = ("setup", "triage", "recovery", "upkeep")
SUPPORTING = ("noop", "local_only", "created", "reused")
# The last three are the words of counts_as for an end that it keeps out of support.
DISPOSITIONS = SUPPORTING + ("blocked", "failed", "uncertain", "confirmed", "unnamed", "resolved")
# The reasons a judgment may have, each with the verdict it belongs to: whether the finding is false.
REASONS = {"wrong detection": True, "right, nothing to do": False, "right, wrong fix": False, "right, good fix": False}


def fits(reason, false):
    """Whether this is one of REASONS, on a judgment with this verdict."""
    return isinstance(reason, str) and REASONS.get(reason) is false


def _name(v):
    return isinstance(v, str) and v != "" and v == v.strip()


# The only accepted times: extended date, T, clock with seconds, Z or a signed offset. A fraction follows seconds only, and
# its digits after the sixth are zeros. fromisoformat accepts more, and each Python version reads some of that differently.
_FRACTION = r"(?:[.,]([0-9]{1,6})0*)?"
_TS = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})" + _FRACTION
                 + r"(?:Z|([+-])([01][0-9]|2[0-3]):([0-5][0-9])(?::([0-5][0-9])" + _FRACTION + r")?)")
# These two only pick the words of a refusal. Text is blamed on its fraction when it has the fields above, with or without
# their dashes and colons, and something after a sixth digit that would be lost. In the clock that can be any other text
# that the runtime reads: what it cannot read as a time has no digits to lose, so _instant asks it about the whole text.
_LONG = re.compile(r"[0-9]{4}(-?)[0-9]{2}\1[0-9]{2}T(?:[01][0-9]|2[0-3])(:?)[0-9]{2}\2[0-9]{2}"
                   r"(?:[.,](?:[0-9]{1,5}|[0-9]{6}[^Z+-]*))?"
                   r"(?:Z|[+-](?:[01][0-9]|2[0-3])(:?)[0-5][0-9](?:\3[0-5][0-9](?:[.,][0-9]+)?)?)")
_EXCESS = re.compile(r"[.,][0-9]{6}0*[^0Z+-]")
_CUT = "has a fraction that cannot be kept exactly"
_BAD = "is missing or invalid"


def _instant(v):
    """The exact UTC instant that a time names, or the words that refuse it."""
    if not isinstance(v, str):
        return _BAD
    match = _TS.fullmatch(v)
    if match is None:
        try:
            return _CUT if _LONG.fullmatch(v) and _EXCESS.search(v) and datetime.fromisoformat(v) else _BAD
        except ValueError:  # no such date or clock, or text that is no time
            return _BAD
    *clock, micros, sign, hours, minutes, seconds, offset_micros = match.groups()
    offset = timedelta(hours=int(hours or 0), minutes=int(minutes or 0), seconds=int(seconds or 0),
                       microseconds=int((offset_micros or "").ljust(6, "0")))
    try:
        local = datetime(*map(int, clock), int((micros or "").ljust(6, "0")), timezone.utc)
        instant = local + offset if sign == "-" else local - offset
        # Python 3.11 and 3.12 read an offset below one second as zero: a time the runtime cannot keep is refused.
        return instant if datetime.fromisoformat(v) == instant else _CUT
    except (ValueError, OverflowError):  # no such date or clock, or outside the years 1 to 9999 in UTC
        return _BAD


def _version(v):
    return isinstance(v, str) and (v == "unknown" or validate.COMMIT.fullmatch(v.removesuffix("-dirty")) is not None)


PAIR = {"cleaner": lambda v: isinstance(v, str) and validate.ID.fullmatch(v),
        "repo": lambda v: isinstance(v, str) and validate.REPO.fullmatch(v)}
OBSERVATION = PAIR | {"case": _name}
JUDGMENT = OBSERVATION | {"ts": lambda v: True,  # _distinct reads it as an instant
                          "false": lambda v: isinstance(v, bool)}
MINUTES = PAIR | {"id": _name, "kind": lambda v: isinstance(v, str) and v in ("avoided", *COSTS),
                  "minutes": lambda v: v is None or type(v) is int and v >= 0}
ATTEMPT = PAIR | {"id": _name, "level": lambda v: isinstance(v, str) and v in validate.LEVELS, "version": _version,
                  "disposition": lambda v: isinstance(v, str) and v in DISPOSITIONS,
                  "evidence": lambda v: isinstance(v, bool)}


def _distinct(what, records, checks, key):
    """The records by identity, a repeat once. Raises ValueError, without quoting a value, on a bad or contradictory one."""
    found, more = {}, {"reason"} if checks is JUDGMENT else set()  # a field that a record may leave out
    for number, record in enumerate(records, 1):
        if not isinstance(record, dict) or record.keys() - more != checks.keys():
            raise ValueError(f"{what} {number}: must have exactly the fields {', '.join(checks)}")
        for field, valid in checks.items():
            if not valid(record[field]):
                raise ValueError(f"{what} {number}: {field} is missing or invalid")
        if "reason" in record and not fits(record["reason"], record["false"]):
            raise ValueError(f"{what} {number}: reason is invalid or belongs to the other verdict")
        if "ts" in record:  # one instant can be written in many ways
            instant = _instant(record["ts"])
            if isinstance(instant, str):
                raise ValueError(f"{what} {number}: ts {instant}")
            record = record | {"ts": instant}
        if found.setdefault(key(record), record) != record:
            raise ValueError(f"{what} {number}: contradicts an earlier record with the same identity")
    return found


def _case(record):
    return record["cleaner"], record["repo"], record["case"]


def by_person(slot):
    """Whether a person settled this slot: it has a resolution, and no read says how it knew the report."""
    return slot["resolution"] is not None and slot["known_by"] not in ("reply", "text")


def counts_as(slot, level):
    """The disposition of an attempt at this level. slot is as status has it, with known_by of its row in starts.

    Three words keep an end out of support: `confirmed`, by a read after an interrupted attempt; `unnamed`, a created issue
    that no stored reply names; `resolved`, by a person, as an end that would support.
    """
    known = slot["resolution"] or slot["state"]
    # A shadow attempt sends nothing, so no report can be its own, whatever a person resolved.
    if slot["hold"] or level == "shadow" and known in ("created", "reused"):
        return "uncertain"
    if by_person(slot):
        return "resolved" if known in SUPPORTING else known
    if slot["state"] == "interrupted":
        return "confirmed"
    return "unnamed" if known == "created" and slot["known_by"] != "reply" else known


def summarize(cleaner, repo, observations, judgments, minutes, attempts):
    """The summary of one cleaner in one repository. Records of other pairs are checked and left out.

    Each argument after repo is a list of dicts with exactly these fields, besides cleaner and repo:
      observations  case: the owner's opaque id of one finding, the same at every sighting
      judgments     case, ts, false (True for a false finding); a later ts revises the case, and the last ten go by each
                    case's latest ts, cases tied at one instant in input order. A ts is YYYY-MM-DDTHH:MM:SS and then Z,
                    +HH:MM or +HH:MM:SS (or -). Seconds, of the clock or of the offset, may have a fraction after a dot
                    or a comma, exact to the microsecond. Any other form is refused. A judgment may also have a reason,
                    one of REASONS that belongs to its verdict, which is checked and changes no count
      minutes       id, kind (avoided, setup, triage, recovery or upkeep), minutes (None when unknown). A rerun repeats
                    the id. Setup counts once per pair. A kind with no record is unknown: a cost of zero is recorded as 0
      attempts      id (one per slot), level, version, disposition (as counts_as gives it), evidence (as in the ledger).
                    Only one of SUPPORTING can support a higher level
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
