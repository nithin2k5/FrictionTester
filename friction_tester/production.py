"""Part-wise production count and batch labels.

Each part number has its own target and PASS count in TBL_PART_PRODUCTION
(db.py). An OK part adds one to its part number's count; when the count reaches
the target, one batch label is printed (the existing label_printer code, with the
batch PRN template, settings test.batch_prn_template), and only after it printed is
that part number's count lowered by the target (normally to 0) and its batch number
raised. A failed print leaves the count as it is; the next PASS (or setting the
target, or loading the part number again) tries again.

Reliability:
* A part is counted at most once: its part id goes into TBL_PRODUCTION_PASSES
  (primary key) in the same transaction as the +1, so a repeated completion signal
  or a retry after a lost acknowledgement cannot count it twice.
* A batch is completed at most once: the update is conditional on the batch number
  that was printed (db.complete_batch), and the console prints one batch per part
  number at a time.
* PASSes that could not be written (database down) wait in settings
  (test.production_pending) and are retried; their part ids keep them idempotent.

These functions are synchronous and run on worker threads; `db` is the db module.
"""


def part_key(record_or_settings):
    """The part number a count belongs to (the model number when the part number is blank)."""
    get = record_or_settings.get
    return (get("part_number") or "").strip() or (get("model") or "").strip()


def batch_due(row):
    return bool(row) and row["target"] > 0 and row["count"] >= row["target"]


def batch_fields(row):
    """Extra label placeholders for a batch label."""
    return {"BATCH_QTY": str(row["target"]), "BATCH_NO": str(row["batch_no"] + 1),
            "BATCH_COUNT": str(row["count"]), "TARGET": str(row["target"])}


def record_pass(db, part, part_uid):
    """Count one OK part (idempotent per part_uid). Returns the part number's row."""
    return db.add_production_pass(part, part_uid)


def finish_batch(db, row, print_label):
    """Print the batch label for `row`, then complete the batch. print_label(row) raises
    on failure, and the count is then left as it is. Returns the updated row."""
    print_label(row)
    return db.complete_batch(row["part"], row["target"], row["batch_no"])
