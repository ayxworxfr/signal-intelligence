"""Display SIE UTC ISO-8601 timestamps in Beijing time in Datasette HTML views.

SIE stores every timestamp as UTC (`2026-12-30T06:04:50Z`). Datasette 0.65 has
no timezone setting and renders the raw string. This plugin uses the
`render_cell` hook to show the same instant in Asia/Shanghai for HTML tables,
while leaving JSON/CSV exports and the underlying database untouched.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from markupsafe import Markup, escape

from datasette import hookimpl

_ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_BEIJING = ZoneInfo("Asia/Shanghai")


@hookimpl
def render_cell(row, value, column, table, database, datasette):
    if not isinstance(value, str) or not _ISO_UTC.match(value):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
            _BEIJING
        )
    except ValueError:
        return None
    return Markup(
        '<span class="sie-beijing-time" title="UTC {}">{} 北京时间</span>'.format(
            escape(value), escape(moment.strftime("%Y-%m-%d %H:%M:%S"))
        )
    )
