"""History is a fixed interval; listening adds a separate, explicit live interval."""
from __future__ import annotations
import hashlib


def context_windows(history, listen_from=None, *, now: int):
    windows = [tuple(history)] if history else []
    if listen_from is not None:
        windows.append((int(listen_from), int(now) + 1))
    return windows


def message_identity(row, profile=None):
    identity = str(row['id'])
    return ('shared:' + hashlib.sha256((profile + ':' + identity).encode()).hexdigest()
            if profile and not identity.startswith('shared:') else identity)


def merge_messages(batches, limit=500, *, profile=None):
    rows = {}
    for batch in batches:
        for row in batch:
            identity = message_identity(row, profile)
            previous = rows.get(identity)
            # Keep native metadata (attachments/recalls) when a shared round-trip
            # contains the same message. Re-importing must not duplicate it.
            if previous and not str(previous['id']).startswith('shared:') and str(row['id']).startswith('shared:'):
                continue
            rows[identity] = row
    def order(row):
        identity = str(row['id'])
        if row.get('source') == 'qq_window' or identity.startswith('window:'):
            return (int(row['ts']), 2, int(identity.rsplit(':', 1)[-1]))
        # Shared hashes encode identity, not time. Preserve the packet/storage
        # order when multiple messages have the same second.
        return (int(row['ts']), 0, int(identity)) if identity.isdigit() else (int(row['ts']), 1, '')
    return sorted(rows.values(), key=order)[-limit:]


def has_new_incoming(previous, current, listen_from, *, profile=None):
    """Initial history, edits/recalls, own replies and duplicate polls never trigger."""
    if previous is None or listen_from is None:
        return False
    seen = {message_identity(row, profile) for row in previous}
    fresh = [row for row in current if message_identity(row, profile) not in seen
             and int(row['ts']) >= listen_from and not row.get('revoked')]
    return bool(fresh and not fresh[-1].get('mine') and current
                and not current[-1].get('mine'))
