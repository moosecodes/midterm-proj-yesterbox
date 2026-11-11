# Fix #3H — Version-aware deletion registry recovery

The off-site deletion registry lives in a **separate private, versioned Spaces bucket**, without the ordinary `production/` 30-day expiration policy. Each deletion creates a unique object key; it must never be overwritten or deleted during ordinary operation.

## Recovery invariant

Before staging any production database snapshot, `reconcile_local_registry` must load **all** historical object versions by `ListObjectVersions`, retrieve each version with `GetObject(VersionId=...)`, validate the key/content binding, and check for delete markers. It must fail closed if any object has multiple versions, any delete marker exists, a version is invalid or unreadable, versioning is not enabled, or a listing is incomplete or cannot be paginated safely.

**Do not automatically remove delete markers or reinstate overwritten content.** These are possible tampering, corruption, or administrative-error signals. Stop the restore, preserve the untouched bucket and host snapshot, and investigate using independent credentials. Historical versions may allow an operator to reconstruct records, but a successful historical read is not proof that the whole registry is complete.

## Critical limitation

S3 versioning is **not WORM/immutable storage**. The API key used for uploads can also delete specific object versions. An attacker or operator who permanently deletes *all* versions of a record can make that record invisible even to `ListObjectVersions`. An empty remote listing is therefore not evidence of an empty historical registry. **Do not enable account deletion until a separate, independently administered, tamper-resistant historical anchor is implemented and disaster-recovery-tested.** This patch deliberately does not claim to solve that problem.

## Non-destructive operational checks

Use the bucket-scoped key to inspect versioning and history without displaying record payloads:

```bash
aws --endpoint-url https://nyc3.digitaloceanspaces.com --region nyc3 \
  s3api get-bucket-versioning --bucket yesterbox-deletion-registry
aws --endpoint-url https://nyc3.digitaloceanspaces.com --region nyc3 \
  s3api list-object-versions --bucket yesterbox-deletion-registry \
  --prefix deletion-registry/v1/ --max-keys 1
```

Never run destructive `delete-object --version-id` during routine testing. Never stage an old backup into the live data directory. Keep `YESTERBOX_ENABLE_ACCOUNT_DELETION=0` while work is incomplete.
