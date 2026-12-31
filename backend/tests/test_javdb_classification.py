"""JavDB list failure classification and detail URI handling, using only synthetic pages."""
import asyncio
import json

import httpx
import pytest

from app import collect_reasons as cr, feed, javdb_auth, repo, sites, sites_javdb, sources


LIST = ('<div class="movie-list"><a class="box" href="/v/test">'
        '<div class="video-title"><strong>ABC-123</strong></div></a></div>')
SKELETON = '<div class="movie-list"><i></i></div>'
NO_ID = LIST.replace('/v/test', '/v/')
TITLE = '<h2 class="title">ABC-123 Example</h2>'
HASH = 'ab' * 20


def _pages(monkeypatch, pages, detail=None):
    calls = []

    async def fake_get(url, **kwargs):
        calls.append('detail' if '/v/' in url else 'list')
        page = detail if '/v/' in url else pages[int(url.rsplit('page=', 1)[1]) - 1]
        if isinstance(page, Exception):
            raise page
        return page.encode(), 'text/html', url

    monkeypatch.setattr(sites_javdb, '_pick', lambda url: (None, None))
    monkeypatch.setattr(sites.net, 'get', fake_get)
    return {'kind': 'javdb', 'params': {'pages': len(pages)}}, calls


@pytest.mark.parametrize('bad_page', [SKELETON, NO_ID], ids=['skeleton', 'invalid-identity'])
@pytest.mark.parametrize('later', [False, True], ids=['first', 'later'])
def test_all_layout_exits_preserve_typed_failure(monkeypatch, bad_page, later):
    source, calls = _pages(monkeypatch, [LIST, bad_page] if later else [bad_page])
    stats, ranks = {}, []
    with pytest.raises(sites_javdb.JavDBListError, match='layout_or_empty') as caught:
        asyncio.run(sites.fetch('javdb', source, stats_out=stats, rank_cb=lambda *a: ranks.append(a)))
    exc = caught.value
    assert isinstance(exc, RuntimeError) and ('后页' in str(exc)) == later
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert not ranks and calls == ['list'] * (1 + later)
    assert cr.classify_exception(exc) == ('list_layout', 0)
    assert isinstance(exc, cr.CollectorStop) and exc.stage == 'list'


@pytest.mark.parametrize('reason', ['list_layout', 'network_error'])
def test_source_round_preserves_list_failure(monkeypatch, reason):
    error = httpx.HTTPStatusError('synthetic', request=httpx.Request('GET', 'https://example.invalid/'),
                                  response=httpx.Response(503))
    source, calls = _pages(monkeypatch, [SKELETON if reason == 'list_layout' else error])
    rounds = []
    monkeypatch.setattr(javdb_auth, 'stored_cookie', lambda: '')
    monkeypatch.setattr(cr, 'get_gate', lambda kind: None)
    monkeypatch.setattr(repo, 'codes_in_source', lambda sid: set())
    monkeypatch.setattr(repo, 'save_feed_state', lambda *a, **kw: None)
    def capture_mark_run(sid, *args, round_ok=None, round_outcome=None, stats=None, **kwargs):
        if round_ok is not None:
            rounds.append((round_ok, round_outcome, json.loads(sources._safe_stats(stats))))

    monkeypatch.setattr(sources, 'mark_run', capture_mark_run)
    monkeypatch.setattr(sources, 'record_round', lambda sid, ok, stats, outcome:
                        rounds.append((ok, outcome, json.loads(sources._safe_stats(stats)))))
    result = asyncio.run(feed.refresh_source(dict(source, name='fixture')))
    assert calls == ['list'] and not result['ok'] and result['outcome'] == 'failed'
    [(ok, outcome, stats)] = rounds
    assert not ok and outcome == 'failed' and stats['stop_stage'] == 'list'
    assert stats['stop_reason'] == reason and stats['reasons'] == {reason: 1}
    assert stats['lists_failed'] == int(reason == 'network_error')
    assert stats.get('list_layout', 0) == int(reason == 'list_layout')


def test_explicit_empty_list_is_still_complete(monkeypatch):
    source, calls = _pages(monkeypatch, ['<div class="movie-list">NO RESULTS</div>'])
    stats = {}
    assert asyncio.run(sites.fetch('javdb', source, stats_out=stats)) == []
    assert calls == ['list'] and stats['list_empty'] == 1 and not stats.get('list_layout')


def _row(uri):
    return f'<div class="magnet-name"><a href="{uri}">Example</a></div>'


def _detail(monkeypatch, body, title=TITLE):
    source, calls = _pages(monkeypatch, [LIST], title + body)
    stats = {}
    items = asyncio.run(sites.fetch('javdb', source, stats_out=stats))
    assert calls == ['list', 'detail'] and stats['http_requests'] == 2
    return items, stats


@pytest.mark.parametrize('scheme', ['magnet', 'MAGNET', 'MaGnEt'])
def test_scheme_case_preserves_parsed_version(monkeypatch, scheme):
    query = f'?dn=Case%20Sensitive&amp;xt=urn:btih:{HASH.upper()}&amp;tr=Example'
    items, stats = _detail(monkeypatch, _row(scheme + ':' + query))
    assert stats['identity_matched'] == stats['details_success'] == stats['anchors_submitted'] == 1
    assert stats['details_failed'] == 0 and len(items) == 1
    assert items[0]['infohash'] == HASH and items[0]['code_key'] == 'ABC123'
    assert items[0]['magnet'] == 'magnet:' + query.replace('&amp;', '&')


def test_mixed_scheme_row_uniqueness_and_deduplication(monkeypatch):
    first = _row(f'magnet:?xt=urn:btih:{HASH}')
    second = _row(f'MAGNET:?xt=urn:btih:{"b" * 40}')
    items, stats = _detail(monkeypatch, '<div class="item" data-size="6000">' + first + second +
                           '</div>' + _row(f'MaGnEt:?xt=urn:btih:{HASH}'))
    assert {item['infohash'] for item in items} == {HASH, 'b' * 40}
    assert all(item['size_bytes'] == 0 for item in items)
    assert stats['anchors_duplicate'] == 1 and stats['anchors_submitted'] == 2


@pytest.mark.parametrize('fragment', ['x', f'xt=urn:btih:{HASH}'], ids=['plain', 'hash-like'])
def test_fragment_sibling_keeps_both_versions_without_shared_row_metadata(monkeypatch, fragment):
    first = f'magnet:?xt=urn:btih:{HASH}'
    second_hash = 'b' * 40
    second = f'magnet:?xt=urn:btih:{second_hash}'
    items, stats = _detail(monkeypatch, '<div class="item" data-size="6000" data-time="2026-01-02">'
                           '<span class="tag">4K</span>' + _row(first) + _row(f'{second}#{fragment}') + '</div>')
    assert {item['infohash']: (item['magnet'], item['size_bytes'], item['time_raw'], item['version_tags'])
            for item in items} == {HASH: (first, 0, '', []), second_hash: (second, 0, '', [])}
    assert stats['anchors_total'] == stats['anchors_submitted'] == 2 and stats['anchors_invalid'] == 0
    assert stats['details_success'] == 1 and stats['details_failed'] == 0


@pytest.mark.parametrize('uri', [
    'magnetize:?xt=urn:btih:' + HASH, 'ｍagnet:?xt=urn:btih:' + HASH,
    'MAGNET://?xt=urn:btih:' + HASH, 'MAGNET:?dn=urn:btih:' + HASH,
    'magnet:?xt=urn:btih:' + HASH + '0', 'MAGNET:?xt=urn:btih:' + 'z' * 40,
    'MAGNET:?xt=urn:btih:' + HASH + '&amp;xt=urn:btih:' + 'b' * 40,
    'magnet:?xt=urn:btih:bad', 'MAGNET:?xt=urn:btih:' + '1' * 32,
    'magnet:?dn=Example#xt=urn:btih:' + HASH,
])
def test_malformed_anchor_cannot_confirm_detail(monkeypatch, uri):
    ratings = []
    monkeypatch.setattr(repo, 'set_rating', lambda *a, **kw: ratings.append(a))
    items, stats = _detail(monkeypatch, '<div><span class="score-stars"></span>4.5</div>' + _row(uri))
    assert not items and stats['detail_structure_unknown'] == 1
    assert stats['details_failed'] == 1 and stats['details_empty'] == 0
    assert not stats['_detail_success'] and not stats['rating_saved'] and not ratings


def test_explicit_empty_detail_still_confirms_no_magnet(monkeypatch):
    items, stats = _detail(monkeypatch, '<div class="magnet-empty">NO MAGNETS</div>')
    assert not items and stats['details_empty'] == 1 and stats['details_failed'] == 0
    assert stats['_detail_success'][0]['result'] == 'no_magnet'


def test_base32_hash_survives_scheme_normalization(monkeypatch):
    items, stats = _detail(monkeypatch, _row('MaGnEt:?xt=urn:btih:' + 'A' * 32))
    assert stats['details_success'] == 1 and items[0]['infohash'] == '0' * 40


def test_truncated_invalid_window_cannot_confirm_a_later_anchor(monkeypatch):
    rows = _row('MAGNET:?xt=urn:btih:bad') * 200 + _row('magnet:?xt=urn:btih:' + HASH)
    items, stats = _detail(monkeypatch, rows)
    assert not items and stats['reasons'] == {'detail_partial': 1}
    assert stats['anchors_invalid'] == 200 and stats['anchors_truncated'] == 1
    assert not stats['_detail_success']


@pytest.mark.parametrize(('title', 'body', 'reason'), [
    (TITLE, f'<div><a href="MAGNET:?xt=urn:btih:{HASH}">elsewhere</a></div>', 'detail_structure_unknown'),
    (TITLE.replace('ABC-123', 'ABC-124'), _row(f'MAGNET:?xt=urn:btih:{HASH}'), 'identity_mismatch'),
    ('<h2 class="title">请先登录</h2>', _row(f'MAGNET:?xt=urn:btih:{HASH}'), 'detail_permission_denied'),
])
def test_scheme_does_not_bypass_existing_gates(monkeypatch, title, body, reason):
    items, stats = _detail(monkeypatch, body, title)
    assert not items and stats['reasons'] == {reason: 1} and not stats['_detail_success']


def test_anchor_window_and_submission_cap_include_mixed_schemes(monkeypatch):
    rows = ''.join(_row(f'{"MaGnEt" if i % 2 else "magnet"}:?xt=urn:btih:{i:040x}') for i in range(201))
    items, stats = _detail(monkeypatch, rows)
    assert len(items) == stats['anchors_submitted'] == 40
    assert stats['anchors_total'] == 201 and stats['anchors_truncated'] == 161
    assert stats['magnets_parsed'] == 200
