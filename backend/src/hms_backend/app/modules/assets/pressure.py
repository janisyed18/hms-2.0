"""The product pressure rating that applies to an asset."""

from __future__ import annotations

from hms_backend.app.modules.assets.models import Asset


def rated_pressures(asset: Asset) -> tuple[str, int, int] | None:
    """``(nominal_bore_id, working_kpa, test_kpa)`` for the hose's bore, or None.

    A separately recorded hose bore takes precedence over the fittings. Legacy assets
    use End A and then End B as before. When the selected hose bore has no rating,
    return None rather than silently using a different bore's pressures.
    """
    bore_id = asset.hose_nominal_bore_id or next(
        (
            end.nominal_bore_id
            for end in sorted(asset.ends, key=lambda configuration: configuration.end)
            if end.deleted_at is None and end.nominal_bore_id is not None
        ),
        None,
    )
    if bore_id is None:
        return None
    for rating in asset.product.pressure_ratings:
        if rating.nominal_bore_id == bore_id and rating.deleted_at is None:
            return bore_id, rating.working_pressure_kpa, rating.test_pressure_kpa
    return None
