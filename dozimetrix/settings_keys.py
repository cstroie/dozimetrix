"""Every key of the ``app_setting`` table, in one place.

Each key belongs to one module, which alone reads and writes it (others call that module).
Listing them here keeps two modules from picking the same key, or one key being a prefix
of another (tests/test_settings_keys.py checks both)."""

from __future__ import annotations

SITE_SETTINGS = "site.settings"  # siteconf
SETUP_DONE = "setup.done"  # setup
SITE = "site"  # setup
REVIEW_SUMMARY = "review.summary"  # review
REVIEW_TODO_PREFIX = "review.todo."  # review
REVIEW_AUDIT_PREFIX = "review.audit."  # review: the mapping audit, + family
DEADLINES_DONE = "deadlines.done"  # deadlines
MERGE_SUGGESTIONS_DISMISSED = "devices.merge_suggestions.dismissed"  # api.admin
MAINTENANCE_STATUS = "maintenance.status"  # maintenance
MAINTENANCE_RULES_HASH = "maintenance.rules_hash"  # maintenance
NOTIFY_SETTINGS = "notify.settings"  # notify
REPORT_DIGESTS = "report.digests"  # digests
MAINTENANCE_JOB = "maintenance.job"  # jobs
QR_DONE_DAYS = "qr.backfill.done_days"  # net.qr
HIS_STATUS = "his.status"  # his.servers
DICOM_CONFIG_IMPORTED = "dicom.config_imported"  # net.nodes
PACK = "pack"  # pack: the country pack in use
POPULATION = "population"  # population: paediatric / mixed / adult
SEEDED_WORKSPACES = "seeds.workspaces"  # seeds.loader: default chart workspaces added so far
LOGINWATCH = "loginwatch.last"  # loginwatch: the last brute-force message


def all_keys() -> dict[str, str]:
    return {k: v for k, v in globals().items() if k.isupper() and isinstance(v, str)}
