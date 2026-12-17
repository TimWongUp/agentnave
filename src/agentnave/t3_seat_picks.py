"""Seat-pick record lines for T3 recommend_seat items (ADR-0150)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from agentnave import seat_picks
from agentnave.t3_cache import DRIVER_PROVIDERS, InstanceAvailability, InstanceModels
from agentnave.t3_seats import T3Candidate

# A seat the pick looked at: public name, role, kind, every candidate in its configured order, and
# the excluded ones with why.
type Considered = tuple[
    str, str, str, Sequence[T3Candidate], Sequence[tuple[T3Candidate, InstanceAvailability]]
]


def _candidate(
    candidate: T3Candidate,
    status: seat_picks.CandidateStatus,
    listing: InstanceModels | None,
    verdict: InstanceAvailability | None = None,
) -> seat_picks.PickCandidate:
    driver = listing.driver if listing is not None else None
    effort = next(
        (
            opt.value
            for opt in candidate.options
            if any(token in opt.id.lower() for token in ("effort", "thinking", "thought"))
        ),
        None,
    )
    return seat_picks.candidate(
        provider=DRIVER_PROVIDERS.get(driver, driver) if driver else None,
        instance=candidate.instance,
        model=candidate.model,
        effort=effort,
        status=status,
        reason=(verdict.reason or "unavailable") if verdict is not None else None,
        resets_at=verdict.resets_at if verdict is not None else None,
        by=verdict.by if verdict is not None else None,
        weight=candidate.weight,
    )


def seats(
    considered: Sequence[Considered],
    picked: str | None,
    ordered: Sequence[T3Candidate],
    probabilities: Mapping[str, float] | None,
    listing: Callable[[T3Candidate], InstanceModels | None],
) -> list[seat_picks.PickSeat]:
    """Each seat with its candidates in their configured order."""
    result: list[seat_picks.PickSeat] = []
    first = ordered[0] if ordered else None
    for name, role, kind, configured, excluded in considered:
        # Configured order, as non-T3 records keep it; `first` is the one the receipt puts first.
        blocked = {id(cand): verdict for cand, verdict in excluded}
        candidates: list[seat_picks.PickCandidate] = []
        for cand in configured:
            if (verdict := blocked.get(id(cand))) is not None:
                candidates.append(_candidate(cand, "skipped", listing(cand), verdict))
            else:
                status: seat_picks.CandidateStatus = (
                    "first" if name == picked and cand is first else "backup"
                )
                candidates.append(_candidate(cand, status, listing(cand)))
        result.append(
            {
                "id": name,
                "name": role,
                "kind": kind,
                "probability": probabilities.get(name) if probabilities is not None else None,
                "candidates": candidates,
            }
        )
    return result
