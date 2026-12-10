# SQLite writer contention

Automation's local SQLite database uses WAL mode and a 30-second busy timeout.
SQLite still permits only one writer at a time. The service runs its HTTP event
handlers and background scheduler in one process, so overlapping writes from
those tasks share that single-writer limit.

## Diagnose

1. Find the configured database path from the Automation configuration without
   printing the full environment or any credentials.
2. Check the process holding the database, `-wal`, or `-shm` files. A local
   SQLite deployment is expected to use one Automation process; investigate
   duplicate service processes before changing timeout or journal settings.
3. Inspect sanitized Automation logs for the failing SQL operation and
   `sqlite3.OperationalError: database is locked`. Do not log request bodies,
   webhook signatures, or secrets.
4. Check `PRAGMA journal_mode` using a read-only connection. A diagnostic
   connection's `PRAGMA busy_timeout` reports only that connection's setting;
   verify application configuration in `openhands/automation/db.py` too.

The scheduler should only update `last_polled_at` for a full batch, when it
needs to rotate past those rows to reach later automations. It commits run
creation before attempting best-effort telemetry. This keeps optional telemetry
outside the scheduler's write transaction and avoids unnecessary writes when
the configured batch is not full.

## Back up before recovery

Never remove the database, `-wal`, or `-shm` files to clear a lock. Before a
restart, migration, or webhook redelivery, create a consistent backup with
SQLite's online backup API. A raw filesystem copy of a live WAL database may
omit committed data still in the WAL.

```python
import sqlite3

source = sqlite3.connect("file:/path/to/automation.db?mode=ro", uri=True)
backup = sqlite3.connect("/secure/backup/automation.db")
try:
    source.backup(backup)
    assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
finally:
    backup.close()
    source.close()
```

Store the backup with restrictive permissions because it contains Automation
state and configuration. Verify the backup file and its integrity before
continuing; leave the original database and its WAL files in place.

## Recovery and verification

After correcting the transaction or write-contention source, restart only the
affected Automation service if required to load the correction. Confirm its
health and readiness endpoints, then confirm the configured database remains
in WAL mode and that a normal service write succeeds. Redeliver only the
original failed GitHub delivery. Verify the delivery's provider ID appears
exactly once in `integration_events`, inspect its `matched_count`, and confirm
any expected `automation_runs` were committed. A successful HTTP response
alone does not prove an automation matched or ran.

Keep the backup until persistence and dispatch have been confirmed. Do not
increase the busy timeout as a substitute for fixing a long or unnecessary
write transaction; the webhook ingress may time out before a longer SQLite
wait expires.
