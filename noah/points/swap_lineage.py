"""Coldkey-swap lineage carried in a points fixture (twin: noah-ts points.ts).

The adapter folds a swapped miner's history into its current coldkey before
the fixture is built (noah.chain.coldkey_lineage). The fixture states that fold
in ``pointsColdkeyLineage`` (present only when a lineage was accepted), so
both engines can check it independently and a retained calculation replays
with the same identities:

* lineages are sorted by current coldkey; each lists two or more members,
  oldest first, ending with the current coldkey;
* member tenures are contiguous: each ends where the next begins and the last
  never ends; consecutive members differ (a coldkey may return later, as in a
  reverse swap A -> B -> A);
* one coldkey's tenures never overlap, across every lineage.

An earlier member may also appear as its own fixture row, receipt or owner:
rows outside its tenures are its own (an old coldkey that registered again).
"""

import re

FIELD = "pointsColdkeyLineage"
_ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{47,49}")


#: Above every real block number (Number.MAX_SAFE_INTEGER + 1 in the twin).
_FOREVER = 2**53


def _whole(value):
    # Same bound as the TypeScript twin's Number.isSafeInteger.
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53 - 1


def folds_of(lineages):
    """Check a stated lineage list; return {member: {current, ...}} for every
    member with a tenure folded into a different current coldkey."""
    if not isinstance(lineages, list) or not lineages:
        raise ValueError("coldkey lineage must be a non-empty list")
    folds, tenures, order = {}, {}, []
    for entry in lineages:
        if not isinstance(entry, dict) or set(entry) != {"coldkey", "members"}:
            raise ValueError("invalid coldkey lineage entry")
        current, members = entry["coldkey"], entry["members"]
        if not isinstance(current, str) or not _ADDRESS.fullmatch(current):
            raise ValueError("invalid coldkey lineage identity")
        if not isinstance(members, list) or len(members) < 2:
            raise ValueError("coldkey lineage needs at least two members")
        order.append(current)
        previous = None
        for index, member in enumerate(members):
            if not isinstance(member, dict) or set(member) != {"coldkey", "fromBlock", "untilBlock"}:
                raise ValueError("invalid coldkey lineage member")
            coldkey, low, high = member["coldkey"], member["fromBlock"], member["untilBlock"]
            if not isinstance(coldkey, str) or not _ADDRESS.fullmatch(coldkey):
                raise ValueError("invalid coldkey lineage member")
            if previous is not None and (coldkey == previous[0] or low != previous[1]):
                raise ValueError("coldkey lineage tenures are not contiguous")
            if not _whole(low):
                raise ValueError("invalid coldkey lineage tenure")
            if index == len(members) - 1:
                if high is not None or coldkey != current:
                    raise ValueError("coldkey lineage must end at its current coldkey")
            else:
                if not _whole(high) or high <= low:
                    raise ValueError("invalid coldkey lineage tenure")
                if coldkey != current:
                    folds.setdefault(coldkey, set()).add(current)
            tenures.setdefault(coldkey, []).append((low, _FOREVER if high is None else high))
            previous = (coldkey, high)
    if order != sorted(order) or len(set(order)) != len(order):
        raise ValueError("coldkey lineages must be sorted by current coldkey")
    for spans in tenures.values():
        spans.sort()
        if any(right[0] < left[1] for left, right in zip(spans, spans[1:])):
            raise ValueError("coldkey lineage tenures overlap")
    return folds


def validate(raw):
    """Check the stated fold; return {member: {current, ...}} (see folds_of)."""
    return folds_of(raw[FIELD])


def owner_at(raw, coldkey, block):
    """The lineage member of current ``coldkey`` that owned at ``block``."""
    for entry in raw.get(FIELD) or ():
        if entry["coldkey"] != coldkey:
            continue
        for member in entry["members"]:
            high = member["untilBlock"]
            if member["fromBlock"] <= block and (high is None or block < high):
                return member["coldkey"]
    return coldkey
