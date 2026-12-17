"""Prove an included block is the ancestor of the finalized head at that height."""

from __future__ import annotations


def prove_ancestry(
    *,
    head_hash: str,
    head_number: int,
    inclusion_hash: str,
    inclusion_number: int,
    header_of,
) -> dict:
    """`header_of(block_hash)` returns `(number, parent_hash)`.

    Matching only the finalized height is not enough. The walk has to land on
    the inclusion hash.
    """
    proof = {
        "finalized_head": head_hash,
        "finalized_head_number": head_number,
        "inclusion_number": inclusion_number,
        "inclusion_hash": inclusion_hash,
        "canonical_hash": None,
        "matches": False,
    }
    if head_number < inclusion_number:
        return proof
    cursor = head_hash
    number, parent = header_of(cursor)
    if number != head_number:
        return proof
    while number > inclusion_number:
        cursor = parent
        next_number, parent = header_of(cursor)
        if next_number != number - 1:
            # Malformed provider data must neither skip ancestry nor loop on a
            # cyclic/non-descending parent chain during receipt reconciliation.
            return proof
        number = next_number
    proof["canonical_hash"] = cursor
    proof["matches"] = number == inclusion_number and cursor.lower() == inclusion_hash.lower()
    return proof


def prove_ancestries(*, head_hash: str, head_number: int, inclusions, header_of) -> list[dict]:
    """Prove multiple inclusions with one descending walk of the same head.

    Each result has exactly the single-inclusion proof shape. A malformed link
    leaves all deeper inclusions unmatched, including when its height repeats.
    """
    proofs, at_height = [], {}
    for inclusion_hash, inclusion_number in inclusions:
        proof = {'finalized_head': head_hash, 'finalized_head_number': head_number,
                 'inclusion_number': inclusion_number, 'inclusion_hash': inclusion_hash,
                 'canonical_hash': None, 'matches': False}
        proofs.append(proof)
        if inclusion_number <= head_number:
            at_height.setdefault(inclusion_number, []).append(proof)
    if not at_height:
        return proofs
    lowest = min(at_height)
    cursor = head_hash
    number, parent = header_of(cursor)
    if number != head_number:
        return proofs
    while True:
        for proof in at_height.get(number, ()):
            proof['canonical_hash'] = cursor
            proof['matches'] = cursor.lower() == proof['inclusion_hash'].lower()
        if number <= lowest:
            return proofs
        cursor = parent
        next_number, parent = header_of(cursor)
        if next_number != number - 1:
            return proofs
        number = next_number
