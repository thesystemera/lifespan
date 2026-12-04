from datetime import datetime, time, timezone, tzinfo
from typing import Any

METRIC_ROW_ID = 0
METRIC_ROW_TYPE = 1
METRIC_ROW_VALUE = 2
METRIC_ROW_UNIT = 3
METRIC_ROW_SOURCE = 4
METRIC_ROW_SOURCE_DOCUMENT_ID = 5
METRIC_ROW_RECORDED_AT = 6
METRIC_ROW_METADATA = 7

def metric_row_attr(row: Any, field: str) -> Any:
    if isinstance(row, tuple):
        idx = {
            "id": METRIC_ROW_ID,
            "metric_type": METRIC_ROW_TYPE,
            "value": METRIC_ROW_VALUE,
            "unit": METRIC_ROW_UNIT,
            "source": METRIC_ROW_SOURCE,
            "source_document_id": METRIC_ROW_SOURCE_DOCUMENT_ID,
            "recorded_at": METRIC_ROW_RECORDED_AT,
            "record_metadata": METRIC_ROW_METADATA,
        }[field]
        return row[idx]
    return getattr(row, field, None)

def metric_row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": metric_row_attr(row, "id"),
        "metric_type": metric_row_attr(row, "metric_type"),
        "value": float(metric_row_attr(row, "value")),
        "unit": metric_row_attr(row, "unit"),
        "source": metric_row_attr(row, "source"),
        "source_document_id": metric_row_attr(row, "source_document_id"),
        "recorded_at": metric_row_attr(row, "recorded_at"),
        "record_metadata": metric_row_attr(row, "record_metadata"),
    }

def metric_local_day(recorded_at: datetime, tz: tzinfo | None = None) -> str:
    utc = (recorded_at if recorded_at.tzinfo else recorded_at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    # Day-granular rows (wearable day_start) are stored at UTC midnight: keep their calendar date.
    if tz is None or utc.time() == time.min:
        return utc.strftime("%Y-%m-%d")
    return utc.astimezone(tz).strftime("%Y-%m-%d")
