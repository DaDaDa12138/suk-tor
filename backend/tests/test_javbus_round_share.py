"""Synthetic, source-scoped share dates from committed JavBus rounds."""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager

import pytest

from app import collect_reasons as cr
from app import config, covers, db, feed, repo, settings_store, sites, sites_javbus, source_health, sources, translate_worker

VALID = 'javbus_share_valid'
LATEST = 'javbus_latest_share_ymd'
MOVIE = {'id': 'SYN-090', 'title': 'Synthetic', 'date': '2020-08-15'}


def _source(kind='javbus'):
    with db.session() as conn:
        sid = conn.execute(
            'INSERT INTO sources(name,url,kind,created_at) VALUES(?,?,?,?)',
            ('Synthetic', 'https://example.invalid', kind, 1),
        ).lastrowid
    return sources.get_source(sid)


@pytest.fixture
def local_db(tmp_path, monkeypatch):
    # These tests commit synthetic time evidence, including rows a migration repairs.
    try:
        with monkeypatch.context() as patch:
            patch.setattr(config, 'DB_PATH', tmp_path / 'javbus-round-share.db')
            settings_store.invalidate()
            source_health.clear_cache()
            db.init_db()
            settings_store.set_many({'auth.enabled': False})
            yield
    finally:
        settings_store.invalidate()
        source_health.clear_cache()


@pytest.fixture
def source(local_db, monkeypatch):
    monkeypatch.setattr(sites_javbus.external_api, '_token', lambda: 'synthetic')
    monkeypatch.setattr(covers, 'enqueue_many', lambda *a: None)
    monkeypatch.setattr(translate_worker, 'enqueue_source_hashes', lambda *a: None)
    monkeypatch.setattr(cr, 'get_gate', lambda *a: None)
    monkeypatch.setattr(cr, 'clear_gate', lambda *a: None)
    return _source()


def _magnet(n, date):
    return {'link': f'magnet:?xt=urn:btih:{n:040x}', 'shareDate': date, 'size': '2GB'}


def _item(n, date, **fields):
    return {**sites_javbus._work_item(MOVIE, MOVIE, _magnet(n, date)), **fields}


def _run(monkeypatch, source, items, **counters):
    async def fetch(kind, src, *, stats_out, **kwargs):
        stats_out.update(counters)
        return items

    monkeypatch.setattr(sites, 'fetch', fetch)
    return asyncio.run(feed.refresh_source(source))


def _health(source):
    return next(s for s in source_health.snapshot()['items'] if s['id'] == source['id'])


def _check(stats, total, valid, latest=None):
    assert stats['items_returned'] == total
    assert type(stats[VALID]) is int and stats[VALID] == valid
    if latest is None:
        assert LATEST not in stats
    else:
        assert type(stats[LATEST]) is int and stats[LATEST] == latest


def test_adapter_dedup_and_shanghai_day_reach_latest_and_history(monkeypatch, source):
    async def fake_json(url, *, stage, **kwargs):
        if stage == 'list':
            return {'movies': [MOVIE, {**MOVIE, 'id': 'SYN-091'}],
                    'pagination': {'currentPage': 1, 'hasNextPage': False}}
        if stage == 'detail':
            return {**MOVIE, 'id': url.rsplit('/', 1)[-1], 'gid': 'g', 'uc': 'u'}
        assert stage == 'magnet'
        if 'SYN-091' in url:
            # This newer date is parsed but the hash already returned in this round.
            return [_magnet(1, '2021-03-20')]
        return [_magnet(1, '2021-02-28'), _magnet(1, '2021-03-01'),
                _magnet(2, '2021-03-01T16:10Z'), _magnet(3, None),
                {'link': 'invalid', 'shareDate': '2021-04-01'}]

    monkeypatch.setattr(sites_javbus, '_get_json', fake_json)
    result = asyncio.run(feed.refresh_source(source))
    assert result['ok'] and result['stats']['javbus_time_ok'] == 4
    _check(result['stats'], 3, 2, 20210302)
    health = _health(source)
    _check(health['last_stats'], 3, 2, 20210302)
    _check(health['latest_round']['stats'], 3, 2, 20210302)
    rid = health['latest_round']['id']
    _run(monkeypatch, source, [])
    _check(_health(source)['latest_round']['stats'], 0, 0)
    page = source_health.rounds_for_source(source['id'])
    _check(page['items'][1]['stats'], 3, 2, 20210302)
    _check(source_health.round_detail(rid)['stats'], 3, 2, 20210302)


def test_current_observation_and_reconciled_source_conflicts(monkeypatch, source):
    sid = source['id']
    repo.upsert_items([_item(11, '2022-04-11'), _item(12, '2022-04-12'),
                       _item(13, '2022-04-13', time_conflict=1), _item(14, '2022-04-14 12:30:15')], sid)
    repo.upsert_items([_item(15, '2022-05-15'), _item(16, '2022-05-16')], _source()['id'])
    result = _run(monkeypatch, source, [
        _item(11, None), _item(12, '2022-05-12'), _item(13, '2022-04-13'),
        _item(14, '2022-04-14'), _item(15, '2022-04-15 12:10:01'), _item(16, 'invalid'),
    ])
    assert result['ok']
    _check(result['stats'], 6, 2, 20220415)
    with db.session() as conn:
        rows = conn.execute('SELECT time_kind,time_conflict,time_precision FROM source_items '
                            'WHERE source_id=? ORDER BY infohash', (sid,)).fetchall()
    assert rows[0]['time_kind'] == 'source_published'  # prior day survives storage only
    assert rows[1]['time_conflict'] and rows[2]['time_conflict']
    assert rows[3]['time_precision'] == 'second'


def test_untrusted_or_future_observations_do_not_fill_missing_dates(monkeypatch, source):
    day = '2021-02-01'
    items = [_item(21, '2021-02-29'), _item(22, '2999-12-31'), _item(23, '1900-01-01'),
             _item(24, day, time_is_proxy=True), _item(25, day, time_conflict=1),
             _item(26, day, time_source='javdb_detail'), _item(27, day, time_kind='first_seen'),
             _item(28, day, time_precision='unknown'), _item(29, day, _share_status='invalid'),
             _item(30, day, source_published_at=True), _item(31, day, source_published_at=0)]
    result = _run(monkeypatch, source, items)
    assert result['ok']
    _check(result['stats'], len(items), 0)
    _check(_health(source)['latest_round']['stats'], len(items), 0)


def test_partial_then_zero_output_failure_and_gate(monkeypatch, source):
    result = _run(monkeypatch, source, [_item(41, '2020-03-04')], javbus_magnets_failed=1)
    assert not result['ok']
    partial = _health(source)['latest_round']
    assert partial['outcome'] == 'partial' and partial['stats']['partial_error'] == 1
    assert result.get('outcome') == partial['outcome']
    _check(partial['stats'], 1, 1, 20200304)
    failed = _run(monkeypatch, source, [], javbus_details_failed=1)
    assert not failed['ok'] and VALID not in failed['stats']
    monkeypatch.setattr(cr, 'get_gate', lambda kind, now=None: {
        'reason': 'rate_limited', 'stage': 'list', 'label': 'synthetic', 'remaining': 42,
        'until': int(now or 0) + 42})
    blocked = _run(monkeypatch, source, [_item(42, '2020-05-01')])
    assert not blocked['ok'] and VALID not in blocked['stats']
    health = _health(source)
    assert VALID not in health['last_stats']
    assert [r['outcome'] for r in health['rounds'][:3]] == ['blocked', 'failed', 'partial']
    assert failed.get('outcome') == health['rounds'][1]['outcome']
    for r in health['rounds'][:2]:
        assert {VALID, LATEST}.isdisjoint(r['stats'])


@pytest.mark.parametrize('failure', ['cursor', 'commit', 'after_commit'])
def test_failure_never_publishes_pending_share_dates(monkeypatch, source, failure):
    atomic = db.atomic

    @contextmanager
    def rollback():
        with atomic() as conn:
            yield conn
            raise RuntimeError('synthetic rollback')

    if failure == 'commit':
        monkeypatch.setattr(db, 'atomic', rollback)
    elif failure == 'after_commit':
        def fail(*args):
            raise RuntimeError('synthetic after commit')
        monkeypatch.setattr(cr, 'clear_gate', fail)
    monkeypatch.setattr(sites_javbus, 'commit_cursor', lambda checkpoint: failure != 'cursor')
    result = _run(monkeypatch, source, [_item(51, '2020-05-01')], _javbus_cursor={'v': 1})
    assert not result['ok']
    health = _health(source)
    assert health['latest_round']['outcome'] == 'failed'
    for stats in [result['stats'], health['last_stats'], health['latest_round']['stats']]:
        assert {VALID, LATEST}.isdisjoint(stats)
    with db.session() as conn:
        count = conn.execute('SELECT count(*) FROM source_items WHERE source_id=?', (source['id'],)).fetchone()[0]
    assert count == int(failure == 'after_commit')


def test_whitelist_legacy_and_non_javbus(monkeypatch, source):
    fields = {'items_returned': 3, VALID: 1, LATEST: 20210302}
    clean = sources._safe_stats({**fields, 'time_raw': 'never public', '_share_status': 'ok'})
    assert json.loads(clean) == source_health._safe_stats(clean) == fields
    rid = sources.record_round(source['id'], True, {'javbus_time_ok': 3, 'items_returned': 3})
    old = source_health.round_detail(rid)
    assert old['legacy'] and {VALID, LATEST}.isdisjoint(old['stats'])
    result = _run(monkeypatch, _source('rss'), [_item(61, '2021-04-20')])
    assert result['ok'] and {VALID, LATEST}.isdisjoint(result['stats'])
