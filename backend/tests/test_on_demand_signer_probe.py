"""Fail-closed signer activity sampling tests; no AWS/Fargate connection."""
from __future__ import annotations

import pytest

from hms_backend.app.tooling.on_demand_signer_probe import (
    SignerActivityError,
    assess_samples,
)

IDENTITY = "a" * 32


def sample(
    started: int = 5, finished: int = 5, generation: str = IDENTITY
) -> dict[str, int | str]:
    return {
        "schema": 1,
        "server_generation": generation,
        "active_render_calls": started - finished,
        "render_started": started,
        "render_finished": finished,
    }


def test_two_idle_samples_are_observations_not_stop_permission() -> None:
    result = assess_samples(sample(), sample())
    assert result["single_observed_signer_idle"] is True
    assert result["sufficient_to_stop_ec2"] is False
    assert "new_render_after_sample" in result["unverified"]


def test_render_during_window_is_not_quiescent() -> None:
    result = assess_samples(sample(), sample(6, 6))
    assert result["single_observed_signer_idle"] is False
    assert result["sufficient_to_stop_ec2"] is False


def test_active_render_is_not_quiescent() -> None:
    result = assess_samples(sample(6, 5), sample(6, 5))
    assert result["single_observed_signer_idle"] is False


@pytest.mark.parametrize("first,second", [
    (sample(), sample(generation="b" * 32)),
    (sample(6, 6), sample(5, 5)),
    (sample(), {"schema": 1}),
    (sample(), {**sample(), "active_render_calls": True}),
    (sample(), {**sample(), "active_render_calls": -1}),
    (sample(), {**sample(), "active_render_calls": 2}),
    (sample(), {**sample(), "schema": 2}),
    (sample(), {**sample(), "server_generation": "unknown"}),
])
def test_invalid_or_ambiguous_signer_observation_fails_closed(
    first: dict[str, int | str], second: dict[str, int | str],
) -> None:
    with pytest.raises(SignerActivityError):
        assess_samples(first, second)
