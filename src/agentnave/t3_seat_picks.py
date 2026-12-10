"""Seat-pick record lines for T3 recommend_seat items (ADR-0150)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from agentnave import seat_picks
from agentnave.t3_cache import DRIVER_PROVIDERS, InstanceAvailability, InstanceModels
from agentnave.t3_seats import T3Candidate

# A seat the pick looked at: public name, role, usable candidates and the excluded ones.
type Considered = tuple[
    str, str, Sequence[T3Candidate], Sequence[tuple[T3Candidate, InstanceAvailability]]
]


def _candidate(
    candidate: T3Candidate,
    status: seat_picks.CandidateStatus,
    listing: InstanceModels | None,
    verdict: InstanceAvailability | None = None,
) -> seat_picks.PickCandidate:
    driver = listing.driver if listing is not None else None
    effort = next((opt.value for opt in candidate.options if "effort" in opt.id.lower()), None)
    return seat_picks.candidate(
        provider=DRIVER_PROVIDERS.get(driver, driver) if driver else None,
        instance=candidate.instance,
        model=candidate.model,
        effort=effort,
        status=status,
        reason=(verdict.reason or "unavailable") if verdict is not None else None,
        resets_at=verdict.resets_at if verdict is not None else None,
        by=verdict.by if verdict is not None else None,
    )


def seats(
    considered: Sequence[Considered],
    picked: str | None,
    ordered: Sequence[T3Candidate],
    probabilities: Mapping[str, float] | None,
    listing: Callable[[T3Candidate], InstanceModels | None],
) -> list[seat_picks.PickSeat]:
    """Each seat with its candidates: the picked seat's in the order given to the boss."""
    result: list[seat_picks.PickSeat] = []
    for name, role, usable, excluded in considered:
        shown = list(ordered) if name == picked else list(usable)
        candidates = [
            _candidate(cand, "first" if name == picked and index == 0 else "backup", listing(cand))
            for index, cand in enumerate(shown)
        ] + [_candidate(cand, "skipped", listing(cand), verdict) for cand, verdict in excluded]
        result.append(
            {
                "id": name,
                "name": role,
                "probability": probabilities.get(name) if probabilities is not None else None,
                "candidates": candidates,
            }
        )
    return result
