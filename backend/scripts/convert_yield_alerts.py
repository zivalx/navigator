"""Convert pre-cutover ^TNX/^TYX alert and watch-target prices to percent.

connectors.yahoo now scales the yield tickers in YIELD_SCALES by 0.1, so
their quotes are in percent. Alerts and watchlist targets created before the
yield cutover (migration 0006) are still in the old x10 unit and are paused
until this script's --apply scales them once.

Run from backend/ inside the API container:
    python -m scripts.convert_yield_alerts            # dry run
    python -m scripts.convert_yield_alerts --apply    # convert, write the marker

Output carries symbols and counts only: never thresholds or targets.
Never touches lots or price snapshots.
"""
import argparse
import sys
from datetime import datetime, timezone
from typing import TextIO

from connectors.yahoo import YIELD_SCALES
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.asset import Asset
from app.models.maintenance import (
    YIELD_ALERTS_CONVERTED_MARKER,
    YIELD_CUTOVER_MARKER,
    MaintenanceRun,
    get_marker,
)
from scripts.audit_asset_currencies import ALERT_FIELDS, _legacy_rows, _utc


def _scale(value: float | None, factor: float) -> float | None:
    return None if value is None else round(value * factor, 10)


def convert(db: Session, *, apply: bool, out: TextIO) -> int:
    """Returns the exit code: 0 done (or nothing to do), 1 no cutover marker."""
    cutover_raw = get_marker(db, YIELD_CUTOVER_MARKER)
    if cutover_raw is None:
        print("no yield cutover marker found (run the migrations first): nothing converted",
              file=out)
        return 1
    if get_marker(db, YIELD_ALERTS_CONVERTED_MARKER) is not None:
        print("yield alert and target conversion already done: nothing to do", file=out)
        return 0
    cutover = _utc(cutover_raw)

    assets = (
        db.query(Asset)
        .filter(func.upper(Asset.symbol).in_(list(YIELD_SCALES)))
        .order_by(Asset.symbol)
        .all()
    )
    rows = []
    for asset in assets:
        alerts, targets = _legacy_rows(db, asset, cutover)
        if alerts or targets:
            print(f"{asset.symbol}: {len(alerts)} alert(s), {len(targets)} watch target(s)"
                  " in the old x10 unit", file=out)
        rows.append((YIELD_SCALES[asset.symbol.upper()], alerts, targets))
    n_alerts = sum(len(a) for _, a, _ in rows)
    n_targets = sum(len(t) for _, _, t in rows)

    if not apply:
        print(f"dry run: {n_alerts} alert(s) and {n_targets} watch target(s) to convert; "
              "re-run with --apply to write", file=out)
        return 0

    for factor, alerts, targets in rows:
        for a in alerts:
            for f in ALERT_FIELDS:
                setattr(a, f, _scale(getattr(a, f), factor))
        for t in targets:
            t.target_price = _scale(t.target_price, factor)
    db.add(MaintenanceRun(name=YIELD_ALERTS_CONVERTED_MARKER, ran_at=datetime.now(timezone.utc)))
    db.commit()
    print(f"applied: {n_alerts} alert(s) and {n_targets} watch target(s) converted", file=out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the conversion (default: dry run)")
    args = parser.parse_args(argv)

    import logging

    from app import database

    # Never let SQL echo (dev mode) print row values.
    database.engine.echo = False
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    db = database.SessionLocal()
    try:
        return convert(db, apply=args.apply, out=sys.stdout)
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
