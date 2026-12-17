"""Who cites whom within a set of OpenAlex works, and the line of development through them."""

from __future__ import annotations

import re
from typing import Any


def first_seen(work: dict[str, Any]) -> str:
    """`YYYY-MM` a work came out. One that was on arXiv is dated by its number there: OpenAlex
    moves the record to the journal version's date, which can be after the works that already cite
    it, or to January when a venue gives only the year."""
    arxiv = str(work.get("arxiv_id") or "") or str(work.get("doi") or "").lower()
    number = re.search(r"(?:^|arxiv\.)(\d\d)(0[1-9]|1[0-2])\.\d", arxiv)
    if number:
        return f"20{number[1]}-{number[2]}"
    return str(work.get("publication_date") or "")[:7]


def citation_map(works: dict[str, dict[str, Any]]) -> tuple[list[str], list[list[int]], list[int]]:
    """`(ids oldest first, [citing, cited] positions, positions of the trunk)`.

    The trunk is the main path of Hummon & Doreian (1989): a citation counts for every way of
    walking from the oldest works to the newest through it, and the heaviest chain is the line.
    """
    ids = sorted(works, key=lambda work_id: (first_seen(works[work_id]), work_id))
    at = {work_id: position for position, work_id in enumerate(ids)}
    cites = [
        [citing, at[ref]]
        for work_id, citing in at.items()
        for ref in dict.fromkeys(works[work_id].get("referenced_works") or [])
        if ref in at and ref != work_id
    ]
    # Forward in time only, so there is no cycle to walk around.
    built_on: list[list[int]] = [[] for _ in ids]
    led_to: list[list[int]] = [[] for _ in ids]
    for citing, cited in cites:
        if cited < citing:
            built_on[citing].append(cited)
            led_to[cited].append(citing)

    ways_in, ways_out = [1] * len(ids), [1] * len(ids)
    for i in range(len(ids)):
        ways_in[i] = sum(ways_in[j] for j in built_on[i]) or 1
    for i in reversed(range(len(ids))):
        ways_out[i] = sum(ways_out[j] for j in led_to[i]) or 1

    weight = [0] * len(ids)
    before: list[int | None] = [None] * len(ids)
    for i in range(len(ids)):
        for j in built_on[i]:
            through = weight[j] + ways_in[j] * ways_out[i]
            if through > weight[i]:
                weight[i], before[i] = through, j
    trunk: list[int] = []
    step = max(range(len(ids)), key=weight.__getitem__) if any(weight) else None
    while step is not None:
        trunk.append(step)
        step = before[step]
    return ids, cites, trunk[::-1]
