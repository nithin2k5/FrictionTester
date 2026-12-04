"""Is the PC's date plausible? A test must not run with the Windows clock set back to an
earlier day: the labels, the traceability serials and the results would carry a wrong date.

Two signs that the PC's date is behind the real date:

    - the scanned label's traceability code was made after "today": its first six digits are
      the date it was made, YYMMDD (261023I1G1A0000118 -> 23 Oct 2026);
    - a part was already tested on a later day than "today" (settings test.latest_date, the
      latest date the app has seen a part saved on).
"""

import datetime


def label_date(trace):
    """The date in a traceability code (YYMMDD at the start), or None when it is not a date."""
    head = (trace or "").strip()[:6]
    if len(head) != 6 or not head.isdigit():
        return None
    try:
        return datetime.date(2000 + int(head[:2]), int(head[2:4]), int(head[4:6]))
    except ValueError:
        return None


def parse_iso(text):
    try:
        return datetime.date.fromisoformat(str(text or "").strip()[:10])
    except ValueError:
        return None


def problem(today, trace=None, latest=None):
    """Why the PC's date `today` cannot be right, or None. trace: a scanned traceability code;
    latest: the latest date a part was saved on (date or ISO text)."""
    made = label_date(trace)
    if made is not None and made > today:
        return (f"The label was made on {made:%d-%m-%Y}, but the PC date is {today:%d-%m-%Y} "
                "- the PC date is behind.")
    last = latest if isinstance(latest, datetime.date) else parse_iso(latest)
    if last is not None and last > today:
        return (f"A part was already tested on {last:%d-%m-%Y}, but the PC date is {today:%d-%m-%Y} "
                "- the PC date has gone back.")
    return None


def later(a, b):
    """The later of two ISO dates (either may be blank), as ISO text."""
    da, db = parse_iso(a), parse_iso(b)
    if da is None or db is None:
        return (da or db).isoformat() if (da or db) else ""
    return max(da, db).isoformat()
