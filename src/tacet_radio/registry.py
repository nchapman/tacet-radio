"""Build the local candidate registry from a full snapshot and Tacet decisions only."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path
from uuid import UUID

from .intake import Row, hold_reason, normalize_listing, stream_hold


def _slug(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value))


def _uuid(value: str) -> str:
    if not isinstance(value, str) or not value or str(UUID(value)) != value:
        raise ValueError(f"Expected canonical Radio Browser UUID: {value!r}")
    return value


def _strings(values: object) -> list[str]:
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("Expected an array of nonempty strings")
    return values


def candidates(rows: list[Row], decisions: Row) -> tuple[dict[str, Row], list[str]]:
    """Group explicit identities only. Neither URL similarity nor network implies identity."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty full Radio Browser snapshot")
    if decisions.keys() - {'stations', 'holds'}:
        raise ValueError("Unexpected editorial section")
    holds = decisions.get('holds', {})
    stations = decisions.get('stations', {})
    if not isinstance(holds, dict) or not isinstance(stations, dict):
        raise ValueError("Expected stations and holds tables")
    for uid, reason in holds.items():
        _uuid(uid)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Missing hold reason for {uid}")

    groups = {}
    owners = {}
    for key, config in stations.items():
        if not _slug(key) or key.startswith('rb-') or not isinstance(config, dict):
            raise ValueError(f"Invalid or reserved station ID: {key}")
        if config.keys() - {'name', 'network_id', 'uuids', 'urls'}:
            raise ValueError(f"Unknown fields for {key}")
        name = config.get('name')
        network = config.get('network_id')
        if not isinstance(name, str) or not name.strip() or (network is not None and not _slug(network)):
            raise ValueError(f"Invalid name or network for {key}")
        urls = _strings(config.get('urls', []))
        uuids = _strings(config.get('uuids', []))
        if not (urls or uuids) or len(set(urls)) != len(urls) or any(stream_hold(u) for u in urls):
            raise ValueError(f"Missing or invalid stream sources for {key}")
        for uid in uuids:
            if _uuid(uid) in owners:
                raise ValueError(f"Duplicate assignment for {uid}")
            owners[uid] = key
        groups[key] = {'name': name.strip(), 'network_id': network, 'urls': urls, 'listings': {}}

    seen = set()
    for raw in rows:
        row = normalize_listing(raw)
        uid = _uuid(row['stationuuid'])
        if uid in seen:
            raise ValueError(f"Duplicate snapshot UUID: {uid}")
        seen.add(uid)
        key = owners.get(uid, f'rb-{uid}')
        if key not in groups:
            groups[key] = {'name': row['name'].strip(), 'network_id': None, 'urls': [], 'listings': {}}
        row['url'] = row['url'].strip()
        row['hold'] = holds.get(uid) or hold_reason(row)
        groups[key]['listings'][uid] = row
    missing = sorted((owners.keys() | holds.keys()) - seen)
    return groups, missing


def sync(db: sqlite3.Connection, rows: list[Row], decisions: Row) -> Row:
    groups, missing = candidates(rows, decisions)
    # One row per broadcast, including held listings as evidence, never as verified streams.
    with db:
        db.execute('''CREATE TABLE IF NOT EXISTS candidates (
            id TEXT PRIMARY KEY, present INTEGER NOT NULL, eligible INTEGER NOT NULL,
            payload TEXT NOT NULL)''')
        db.execute('BEGIN IMMEDIATE')
        previous = {key for key, in db.execute('SELECT id FROM candidates WHERE present')}
        changes = db.total_changes
        eligible = 0
        for key, group in groups.items():
            listings = group['listings'].values()
            ready = bool(group['urls']) or any(not r['hold'] for r in listings)
            eligible += ready
            payload = json.dumps(group, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            db.execute('''INSERT INTO candidates VALUES (?, 1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET present=1, eligible=excluded.eligible, payload=excluded.payload
                WHERE NOT present OR payload != excluded.payload OR eligible != excluded.eligible''',
                (key, ready, payload))
        updated = db.total_changes - changes
        absent = previous - groups.keys()
        db.executemany('UPDATE candidates SET present=0, eligible=0 WHERE id=?', [(k,) for k in absent])
    return {'listings': len(rows), 'groups': len(groups), 'eligible': eligible,
            'written': updated, 'retired': len(absent), 'missing_uuids': missing}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path, help='complete Radio Browser JSON array, not a delta')
    parser.add_argument('--editorial', type=Path, default=Path('editorial/stations.toml'))
    parser.add_argument('--db', type=Path, default=Path('data/registry.sqlite'))
    args = parser.parse_args()
    rows = json.loads(args.snapshot.read_text(encoding='utf-8'))
    decisions = tomllib.loads(args.editorial.read_text(encoding='utf-8'))
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.db)) as db:
        print(json.dumps(sync(db, rows, decisions), indent=2))


if __name__ == '__main__':
    main()
