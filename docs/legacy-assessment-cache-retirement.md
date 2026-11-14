# Fix #3G — shared legacy assessment cache retirement

The legacy `assessment_cache.AssessmentCache` stores validated assessment JSON
(summaries, actions, deadlines) in a global `assessments.sqlite3` table with
`cache_key`, `payload`, and `created_utc`. Its SHA-256 key includes the mailbox
address, but **there is no recoverable owner ID on the stored row**. It is
unsafe to infer a user's ownership from a hash or guess from message content.

## Safeguard

When `YESTERBOX_MULTIUSER=1`, `inbox_assessment.assess_inbox` ignores the shared
cache, even when `YESTERBOX_DISABLE_CACHE` is unset. This applies to both the
multi-user worker and any legacy assessment code that might execute in the
production process. Standalone CLI mode still caches as before. A future
per-account assessment cache must use the authenticated internal user ID and
must be included in account deletion, backups, and write fencing.

**Replacement:** multi-user mode now caches assessments per account in
`api/assessment_store.py`. Rows carry the authenticated internal user ID, live
in the jobs database (so they share its backups), are included in account
export, and are removed on Google disconnect and account deletion. The legacy
shared cache is still never read or written in multi-user mode. This change
does not erase Gmail messages, Gmail drafts, or job results.

## Production retirement (separate, controlled operation)

1. Keep account deletion disabled. Do not remove the legacy database while
   production still runs old code that can read or recreate it.
2. Verify the new application image has `YESTERBOX_MULTIUSER=1`, passes tests,
   and has been safely deployed with the rest of the deletion protections.
3. During an approved maintenance window, stop **all** processes that could
   open the cache, including the API, worker, and any legacy CLI jobs.
4. Verify the known cache file path and table name, inventory remaining row
   counts (no payloads or private identifiers), and obtain any operator-
   approved evidence needed for audit. Do **not** migrate the unowned rows to
   a particular user or upload them as part of the independent deletion
   registry.
5. Remove only the verified legacy cache database and any SQLite WAL/SHM
   companions while processes are stopped; preserve all other SQLite files.
   Do not claim complete physical erasure of old disk snapshots or prior
   backups until their retention and destruction are independently verified.
6. Restart the approved image; verify that the legacy database is not
   recreated and account-owned assessment jobs still work. Record the
   completed cleanup in the deployment change log.

The existing production backup excludes this database, but historical server
snapshots might include it. Review their retention separately. Do not run the
retirement procedure before completing the remaining account-deletion safety
and disaster-recovery work.
