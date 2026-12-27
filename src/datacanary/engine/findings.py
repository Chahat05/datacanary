"""Finding: one verified difference between two snapshots, with the SQL that proves it.

Adapted from parity (MIT, same author)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

SEVERITY = {
    "emptied_values": "high",
    "shortened_values": "high",
    "missing_table": "high",
    "dropped_rows": "high",
    "extra_rows": "high",
    "duplicated_rows": "high",
    "row_count_mismatch": "high",
    "content_mismatch": "high",
    "missing_column": "high",
    "swapped_columns": "high",
    "orphaned_fk": "high",
    "timezone_shift": "high",
    "off_by_one_date": "high",
    "code_mapping": "high",
    "value_mismatch": "high",
    "decimal_rounding": "medium",
    "truncated_string": "medium",
    "date_format": "medium",
    "type_change": "medium",
    "distribution_shift": "medium",
    "null_to_empty": "low",
    "empty_to_null": "low",
    "case_whitespace": "low",
}

SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}

#: Categories that lose information. A silent one of these fails the default policy.
DESTRUCTIVE = {"missing_table", "dropped_rows", "missing_column", "emptied_values", "shortened_values",
               "truncated_string", "row_count_decrease"}

EXPLAIN = {
    "emptied_values": "Values that had content before the run are now NULL or empty.",
    "shortened_values": "Values are shorter than before the run. Content was cut.",
    "missing_table": "The table (or file) existed before the run and is gone after it.",
    "dropped_rows": "Rows that existed before the run are gone after it.",
    "extra_rows": "Rows that did not exist before the run were added.",
    "duplicated_rows": "The same key now appears more than once. Joins on this table will fan out and double-count.",
    "row_count_mismatch": "Row counts changed on a table without a usable key, so datacanary cannot say which rows.",
    "content_mismatch": "Compared as a multiset of whole rows, before and after hold different rows.",
    "missing_column": "A column that existed before the run is gone. Its data is gone.",
    "swapped_columns": "Each column now holds the other column's old values, typical of a positional INSERT "
                       "with the wrong column order.",
    "timezone_shift": "Every changed timestamp moved by a whole number of hours: a timezone conversion was applied "
                      "(or applied twice).",
    "off_by_one_date": "Every changed date moved by exactly one day, typical of casting a DATE through a timestamp "
                       "in another timezone.",
    "code_mapping": "One code value was consistently replaced by another. Reports and filters that use the old "
                    "code silently lose those rows.",
    "value_mismatch": "Values differ for matched keys and no single known pattern explains all of them.",
    "decimal_rounding": "Numeric values lost precision: every change is a rounding of the old value.",
    "truncated_string": "Values were cut off: each new value is a prefix of the old one.",
    "date_format": "The same dates, written in a different text format. Anything that parses this column breaks.",
    "type_change": "The column's data type changed. Values may compare equal as text but sorting, math and joins "
                   "behave differently.",
    "distribution_shift": "Aggregate profile (nulls, distinct values, min/max, checksum) differs between sides.",
    "null_to_empty": "NULLs became empty strings. IS NULL filters and COUNT(column) now return different answers.",
    "empty_to_null": "Empty strings became NULL.",
    "case_whitespace": "Values differ only by letter case or leading/trailing whitespace. Equality joins and GROUP "
                       "BY on this column will split or miss rows.",
}


@dataclass
class Finding:
    table: str
    category: str
    title: str
    query: str              # evidence query, runs in a session with `before` and `after` attached
    sql: str                # the same query with ATTACH lines, copy-paste runnable
    row_count: int          # rows the evidence query returns
    columns: list[str] = field(default_factory=list)
    sample: list[dict] = field(default_factory=list)
    pattern_query: str | None = None   # must return 0 for the diagnosis to hold
    pattern_result: int | None = None
    confidence: float = 0.99
    check: str = ""
    details: dict = field(default_factory=dict)

    @property
    def severity(self) -> str:
        return SEVERITY.get(self.category, "medium")

    @property
    def destructive(self) -> bool:
        """True when the change lost information (rows, columns, or value content)."""
        if self.category in DESTRUCTIVE:
            return True
        if self.category == "row_count_mismatch":
            return (self.details.get("after_rows") or 0) < (self.details.get("before_rows") or 0)
        return bool(self.details.get("lossy_rows"))

    @property
    def id(self) -> str:
        cols = "+".join(sorted(self.columns)) if self.columns else "_rows"
        return f"{self.table}.{cols}.{self.category}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        d["severity"] = self.severity
        d["destructive"] = self.destructive
        d["explanation"] = EXPLAIN.get(self.category, "")
        return d
