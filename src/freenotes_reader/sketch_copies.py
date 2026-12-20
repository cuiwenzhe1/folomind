"""Recognise exactly one observed pair of cross-block sample encodings."""
from itertools import zip_longest
import math

from .wire import fields


def _pairs(left, right, nested_tag):
    """Keep order, multiplicity and exact bytes outside the nested field."""
    for a, b in zip_longest(fields(left, encoded=True), fields(right, encoded=True)):
        if not a or not b or a[0] != b[0]:
            yield None
            return
        if a[0] == nested_tag:
            yield a[1], b[1]
        elif a[2] != b[2]:
            yield None
            return


def _sample(raw, extended):
    # Match exact wire tags (field number << 3 | wire type). Fields 4 and
    # 7 must both be fixed64, between size and the common suffix.
    # Only the presence of BOTH extra doubles may differ. Their meaning
    # is unknown. Never treat two distinct extended variants as equivalent.
    parts = []
    for field in fields(raw, encoded=True):
        if len(parts) >= 6:
            return None
        parts.append(field)
    tags = [item[0] for item in parts]
    prefix = [10, 26] + ([33, 57] if extended else [])
    if tags not in (prefix + [81], prefix + [72, 81]):
        return None
    if extended:
        if not all(math.isfinite(v) for _, v, _ in parts[2:4]):
            return None
        del parts[2:4]
    return [fragment for _, _, fragment in parts]


def sample_variant(left, right):
    """Only called on unequal raw strokes. All points must follow the same rule."""
    short, long = sorted((left, right), key=len)
    pairs = _pairs(short, long, 4*8+2)
    data = next(pairs, None)
    if not data or any(True for _ in pairs):
        return False
    count = 0
    for pair in _pairs(*data, 2*8+2):
        if not pair:
            return False
        point = _sample(pair[0], False)
        if not point or point != _sample(pair[1], True):
            return False
        count += 1
    return count > 0
