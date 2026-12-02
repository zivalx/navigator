"""Link the exchange listings of one company (TEVA / TEVA.TA) for every stock asset.

Run from backend/ inside the API container:
    python -m scripts.link_companies            # dry run: prints what would link
    python -m scripts.link_companies --apply    # write the links (safe to re-run)

Output carries symbols, company names and counts only: never quantities or costs.
"""
import argparse
import asyncio
import sys
from typing import TextIO

from sqlalchemy.orm import Session

from app.services.company_links import LinkResult, relink_all


async def run(db: Session, apply: bool = False, out: TextIO = sys.stdout, provider=None) -> int:
    def show(symbol: str, result: LinkResult) -> None:
        if result.status == "linked":
            print(f"{symbol} -> {result.company_name}: {', '.join(result.symbols)}", file=out)

    counts = await relink_all(db, provider=provider, apply=apply, on_result=show)
    print(
        f"linked {counts['linked']}, no match {counts['no_match']}, "
        f"no long name {counts['no_long_name']}, errors {counts['error']}",
        file=out,
    )
    if not apply:
        print("dry run: nothing written", file=out)
    total = sum(counts.values())
    return 1 if total and counts["error"] == total else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the links (default: dry run)")
    args = parser.parse_args(argv)

    import logging

    from app.database import SessionLocal, engine

    # Never let SQL echo (dev mode) print row values.
    engine.echo = False
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    db = SessionLocal()
    try:
        return asyncio.run(run(db, apply=args.apply))
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
