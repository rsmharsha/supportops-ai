import logging
import time
from pathlib import Path

from app.config import PROJECT_ROOT

LOG_FILE = PROJECT_ROOT / "logs" / "application.log"
# Parent logger for every product service, e.g. "syncora.replenishment".
PRODUCT_LOGGER_NAME = "syncora"


def build_file_handler(log_file: Path) -> logging.FileHandler:
    """A handler that writes lines in the application log format, so tests can produce a real-looking log."""
    log_file.parent.mkdir(exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    # UTC, so log times line up with the UTC timestamps stored in MySQL.
    formatter.converter = time.gmtime
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logging.addLevelName(logging.WARNING, "WARN")
    return file_handler


def configure_logging(log_file: Path = LOG_FILE) -> None:
    """Send product service log lines to the application log. Calling it again does nothing."""
    product_logger = logging.getLogger(PRODUCT_LOGGER_NAME)
    if product_logger.handlers:
        return
    product_logger.addHandler(build_file_handler(log_file))
    product_logger.setLevel(logging.INFO)


def format_fields(fields: dict) -> str:
    parts = []
    for key, value in fields.items():
        if value is None:
            continue
        text = str(value)
        if " " in text:
            text = f'"{text}"'
        parts.append(f"{key}={text}")
    return " ".join(parts)


def log_event(logger: logging.Logger, level: int, code: str, msg: str, **fields) -> None:
    """Write one key=value line. Fields keep the order they are passed in, and None values are left out."""
    field_text = format_fields(fields)
    logger.log(level, f'{field_text} code={code} msg="{msg}"')
