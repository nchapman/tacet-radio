"""Plan one offline editorial pass over verifier rejections. Never write or approve cards."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from . import assemble
from .staged import advance, nonempty, valid_card
from .util import write_json_atomic


def supported(run, name):
    sources = run.get('sources')
    if (run.get('name') != name or not nonempty(run.get('attribution'))
            or not isinstance(sources, list) or not isinstance(run.get('candidate'), dict)
            or not valid_card(run['candidate']) or not nonempty(run.get('verdict'))):
        return False
    # Replay only the local evidence checks, including the original quote-to-source binding.
    check = {'sources': sources}
    if advance('identify', check, run) != 'extract':
        return False
    return (all(isinstance(sources[i], dict) and nonempty(sources[i].get('text')) for i in check['indices'])
            and advance('extract', check, run) == 'write' and check['facts'] == run['facts'])


def plan(batches, stations, view, banks):
    by_channel, by_home = defaultdict(list), defaultdict(list)
    titles = {s['id']: s['name'] for s in stations}
    for station in stations:
        key = station['id']
        if key in banks:
            by_channel[banks[key]].append(station)
        if nonempty(station['homepage']):
            by_home[station['homepage']].append(station)

    items, incomplete = [], []
    for path in batches:
        rows = json.loads(path.read_text())['rows']
        for key, row in rows.items():
            if row['status'] != 'rejected' or row.get('selection', {}).get('verdict') != 'case':
                continue
            run = row.get('description_run', {})
            name = view[key]['name']
            if run.get('status') != 'rejected' or not supported(run, name):
                incomplete.append(key)
                continue
            channel, home = banks.get(key), row.get('homepage')
            matches = {s['id']: 'bank_channel' for s in by_channel.get(channel, [])}
            for station in by_home.get(home, []):
                other = station['id']
                if other in matches or (channel and other in banks):
                    continue  # Distinct bank channels can share a homepage and display name.
                if name.casefold() == view[other]['name'].casefold():
                    matches[other] = 'homepage_and_feed_name'
                elif run['candidate']['title'].casefold() == station['name'].casefold():
                    # A rejected title may have lost a sibling qualifier. Only a lead.
                    matches[other] = 'homepage_and_proposed_title'
            action = 'review_identity'
            if matches:
                action = ('hold_title_lead' if set(matches.values()) == {'homepage_and_proposed_title'}
                          else 'hold_overlap')
            items.append({'id': key, 'batch': path.name, 'name': name, 'homepage': home,
                          'channel': channel, 'action': action,
                          'matches': [{'id': k, 'name': view[k]['name'], 'title': titles[k], 'basis': basis}
                                      for k, basis in matches.items()],
                          'selection': row['selection'], 'attribution': run['attribution'],
                          'facts': [{**f, 'url': run['sources'][f['source']].get('url')} for f in run['facts']],
                          'candidate': run['candidate'], 'critique': run['verdict']})
    return {'policy': 'Hold overlaps and uncertain identities. Confirm the exact feed and durable facts '
                      'before at most one rewrite and independent verification. Otherwise abstain.',
            'counts': Counter(item['action'] for item in items), 'incomplete': incomplete, 'items': items}


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    paths = assemble.batch_paths()
    # Validate complete frozen coverage and compare only against unheld preview stations.
    catalog, audit, view = assemble.load(paths, partial=False)
    channels = json.loads(Path('data/banks.json').read_text())['channels']
    banks = {member: key for key, channel in channels.items() for member in channel['members']}
    report = plan(paths, catalog['stations'], view, banks)
    report.update(snapshot=audit['snapshot'], processed=audit['processed'], status=audit['status'])
    write_json_atomic(assemble.ROOT / 'repair-plan.json', report)
    print(f"{len(report['items'])} complete rejections: {dict(report['counts'])}; "
          f"{len(report['incomplete'])} incomplete")


if __name__ == '__main__':
    main()
