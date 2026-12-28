# vendor/

Third-party repositories checked out for audit only. They are **not** imported, installed,
or executed by UVLE. Revisions are pinned in [VENDOR_LOCK.json](VENDOR_LOCK.json) and verified by
`uvle doctor`. The audit itself is in [docs/REPOSITORY_AUDIT.md](../docs/REPOSITORY_AUDIT.md).

To move a pin: update the checkout, re-audit the diff, update the lock and the audit document.
