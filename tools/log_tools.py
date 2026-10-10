import re
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from app.logging_setup import LOG_FILE
from tools.common import ToolError, as_utc

LINE_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (\w+) (.*)$")
# key=value, where a value containing spaces is wrapped in double quotes.
FIELD_PATTERN = re.compile(r'(\w+)=("[^"]*"|\S+)')


class LogEntry(BaseModel):
    timestamp: datetime
    level: str
    code: str | None
    run_id: str | None
    message: str | None
    fields: dict[str, str]
    raw_line: str


def parse_log_line(line: str) -> LogEntry | None:
    """Turn one application log line back into its fields. Returns None for lines in another format."""
    line_match = LINE_PATTERN.match(line.strip())
    if line_match is None:
        return None
    timestamp_text, level, rest = line_match.groups()
    fields = {key: value.strip('"') for key, value in FIELD_PATTERN.findall(rest)}
    return LogEntry(
        timestamp=datetime.strptime(timestamp_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC),
        level=level,
        code=fields.get("code"),
        run_id=fields.get("run_id"),
        message=fields.get("msg"),
        fields=fields,
        raw_line=line.strip(),
    )


def read_customer_entries(customer_id: int, log_file: Path) -> list[LogEntry]:
    if not log_file.exists():
        return []
    entries = []
    for line in log_file.read_text(encoding="utf-8").splitlines():
        entry = parse_log_line(line)
        if entry is not None and entry.fields.get("customer") == str(customer_id):
            entries.append(entry)
    return entries


def search_logs(
    customer_id: int,
    code: str | None = None,
    product_id: int | None = None,
    warehouse_id: int | None = None,
    level: str | None = None,
    since: datetime | None = None,
    limit: int = 50,
    log_file: Path = LOG_FILE,
) -> list[LogEntry]:
    """Search the application log for one customer. Returns the most recent matching lines, oldest first.

    Filters are optional and combined. `since` is UTC. Level is INFO or WARN.
    """
    if limit < 1:
        raise ToolError("limit must be at least 1")
    wanted_level = level.upper().replace("WARNING", "WARN") if level else None
    since_utc = as_utc(since) if since else None

    matches = []
    for entry in read_customer_entries(customer_id, log_file):
        if code is not None and entry.code != code:
            continue
        if product_id is not None and entry.fields.get("product") != str(product_id):
            continue
        if warehouse_id is not None and entry.fields.get("warehouse") != str(warehouse_id):
            continue
        if wanted_level is not None and entry.level != wanted_level:
            continue
        if since_utc is not None and entry.timestamp < since_utc:
            continue
        matches.append(entry)
    return matches[-limit:]


def get_run_log(customer_id: int, run_id: str, log_file: Path = LOG_FILE) -> list[LogEntry]:
    """Every log line of one replenishment run, in order, from RUN_STARTED to RUN_COMPLETED."""
    return [entry for entry in read_customer_entries(customer_id, log_file) if entry.run_id == run_id]
