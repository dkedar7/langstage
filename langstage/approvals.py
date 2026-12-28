"""Checking an answer against the approvals a turn paused on (gh #272).

Parallel branches can each pause for an approval. Core then sends one ``interrupt``
frame per approval, each with its own ``interrupt_id``, and the answer is a map from id
to decision list. With one approval pending the answer is the plain decision list.
"""
from __future__ import annotations

from typing import Any

from langstage_core.resume import decision_problems

#: A decision list, or decision lists keyed by interrupt id.
Decisions = list[dict[str, Any]] | dict[str, list[dict[str, Any]]]


def pending_approvals(interrupt: Any) -> list[dict[str, Any]]:
    """Every approval an ``interrupt`` payload stands for: its ``interrupts`` when it
    carries several (a paused task, a reopened conversation), else the payload itself."""
    if not isinstance(interrupt, dict):
        return []
    several = interrupt.get("interrupts")
    return list(several) if isinstance(several, list) and several else [interrupt]


def answer_problems(decisions: Decisions, approvals: list[dict[str, Any]]) -> list[str]:
    """Why ``decisions`` can't answer ``approvals``; empty when it can. With no known
    approvals (a server that restarted) nothing is checked here: core reads them from
    the checkpoint and checks the answer itself."""
    if isinstance(decisions, list):
        if len(approvals) > 1:
            ids = ", ".join(repr(a.get("interrupt_id")) for a in approvals)
            return [
                f"{len(approvals)} approvals are waiting ({ids}); answer each one by its "
                'interrupt id: "decisions": {"<interrupt_id>": [{"type": ...}], ...}'
            ]
        return decision_problems({"decisions": decisions}, approvals[0] if approvals else None)
    if not decisions:
        return ["no decisions were given"]
    by_id = {a.get("interrupt_id"): a for a in approvals}
    problems = []
    for iid, answer in decisions.items():
        if approvals and iid not in by_id:
            problems.append(f"no pending approval has the interrupt id {iid!r}")
            continue
        problems += [f"{iid}: {p}" for p in decision_problems({"decisions": answer}, by_id.get(iid))]
    return problems
