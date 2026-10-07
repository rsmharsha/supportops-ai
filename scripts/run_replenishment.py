"""Run replenishment for one customer against the lab database and write the result to the application log."""

import argparse
import sys

from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app.config import ConfigError
from app.database.engine import get_engine
from app.logging_setup import LOG_FILE, configure_logging
from app.services.replenishment_service import UnknownCustomerError, run_replenishment


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run replenishment for one customer.")
    parser.add_argument("customer_id", type=int, help="e.g. 101 for Atlas Machinery")
    parser.add_argument("--product", type=int, help="only plan this product")
    parser.add_argument("--warehouse", type=int, help="only plan this warehouse")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    configure_logging()
    try:
        engine = get_engine()
    except ConfigError as error:
        print(f"Config problem: {error}")
        return 1

    try:
        with Session(engine) as session:
            summary = run_replenishment(session, args.customer_id, args.product, args.warehouse)
            session.commit()
    except UnknownCustomerError as error:
        print(error)
        return 1
    except OperationalError as error:
        print(f"Database error: {error.orig}")
        return 1
    finally:
        engine.dispose()

    print(
        f"Run {summary.run_id} for customer {summary.customer_id}: "
        f"{summary.generated} generated, {summary.not_needed} not needed, {summary.skipped} skipped"
    )
    print(f"Details in {LOG_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
