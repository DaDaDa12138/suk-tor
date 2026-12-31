"""JavDB list failure classification and detail URI handling, using only synthetic pages."""
import asyncio
import json

import httpx
import pytest

from app import (
    collect_reasons as cr,
    config,
    covers,
    db,
    feed,
    javdb_auth,
    numbering,
    repo,
    rules,
    settings_store,
    sites,
    sites_javdb,
    source_health,
    sources,
    translate_worker,
)
from app.main import app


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


VALID_BOX = ('<a class="box" href="/v/AAA111">'
             '<div class="video-title"><strong>ABC-123</strong> One</div>'
             '<div class="meta">2026-12-20</div></a>')
NO_ID_BOX = ('<a class="box" href="/v/">'
             '<div class="video-title"><strong>NOP-001</strong> Missing ID</div>'
             '<div class="meta">2026-12-20</div></a>')
VALID_DETAIL = (
    '<html><body><h2 class="title">ABC-123 Example</h2>'
    '<div class="panel-block"><strong>番號:</strong><span class="value">ABC-123</span></div>'
    '<div class="panel-block"><strong>類別:</strong><a href="/tags?c1">Drama</a></div>'
    '<div class="panel-block"><strong>片商:</strong><a href="/makers/x">Maker</a></div>'
    f'<div class="magnet-name"><div class="item" data-size="6000">'
    f'<a href="magnet:?xt=urn:btih:{HASH}">Example</a></div></div>'
    '</body></html>'
)


def _bad_box(href: str, code: str = 'BAD-001') -> str:
    return (f'<a class="box" href="{href}">'
            f'<div class="video-title"><strong>{code}</strong> Bad</div>'
            '<div class="meta">2026-12-20</div></a>')


def _list_page(*boxes: str) -> str:
    return '<div class="movie-list">' + ''.join(boxes) + '</div>'


@pytest.fixture
def feed_env(tmp_path, monkeypatch):
    async def no_background_action(*args, **kwargs):
        return None

    with monkeypatch.context() as m:
        m.setattr(config, 'DB_PATH', tmp_path / 'javdb-layout.sqlite')
        settings_store.invalidate()
        db.init_db()
        settings_store.set_many({'auth.enabled': False})
        with db.session() as conn:
            for table in ('source_items', 'detail_state', 'detail_pending',
                          'source_rounds', 'torrents', 'sources', 'feed_state',
                          'site_codes'):
                try:
                    conn.execute(f'DELETE FROM "{table}"')
                except Exception:
                    pass
            conn.execute('DELETE FROM settings WHERE key=?', (cr.GATE_SETTING,))
        settings_store.invalidate()
        m.setattr(javdb_auth, 'stored_cookie', lambda: '')
        m.setattr(sites_javdb, '_pick', lambda url: (None, None))
        m.setattr(sites_javdb, '_DETAIL_CACHE', {})
        m.setattr(sites_javdb, '_DETAIL_LOCKS', {})
        m.setattr(sites, 'backfill_meta', no_background_action)
        m.setattr(covers, 'enqueue_many', lambda *args, **kwargs: None)
        m.setattr(translate_worker, 'enqueue_source_hashes', lambda *args, **kwargs: None)
        m.setattr(rules, 'apply_new', no_background_action)
        feed.RUNNING_SOURCE_ID = None
        feed.RUNNING_SOURCE_NAME = None
        feed.RUNNING_SINCE = 0.0
        feed._RETRY_INFLIGHT = None
        feed._RETRY_TASK = None
        feed._LAST_MANUAL_RETRY.clear()
        feed._refresh_lock = asyncio.Lock()
        source_health.clear_cache()
        try:
            yield
        finally:
            source_health.clear_cache()
            settings_store.invalidate()


def _feed_source(name: str, *, pages: int = 1, max_details: int = 1,
                 path: str | None = None) -> dict:
    slug = ''.join(ch if ch.isalnum() else '-' for ch in name).strip('-') or 'source'
    params = {'scope': 'censored', 'pages': pages, 'max_details': max_details}
    if path:
        params['path'] = path
    return sources.save_source({
        'name': name, 'kind': 'javdb',
        'url': f'https://example.invalid/javdb/{slug}',
        'params': params,
    })


def _rounds(sid: int) -> list[tuple[int, int, dict]]:
    with db.session() as conn:
        rows = conn.execute(
            'SELECT id, ok, stats FROM source_rounds WHERE source_id=? ORDER BY id', (sid,)
        ).fetchall()
    return [(int(row['id']), int(row['ok']), json.loads(row['stats'] or '{}')) for row in rows]


def _health_item(sid: int) -> tuple[dict, dict]:
    source_health.clear_cache()

    async def get():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url='http://test') as client:
            response = await client.get('/api/sources/health')
            assert response.status_code == 200
            return response.json()

    body = asyncio.run(get())
    return next(item for item in body['items'] if item['id'] == sid), body


@pytest.mark.parametrize('bad_href', [
    'http://[bad',
    'http://javdb.com／evil/v/ABC123',
], ids=['invalid-ipv6', 'invalid-nfkc-netloc'])
def test_bad_box_href_is_list_layout_not_unknown_result(feed_env, monkeypatch, bad_href) -> None:
    source = _feed_source('Single bad href')
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        return _list_page(_bad_box(bad_href)).encode(), 'text/html', url

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 1 and calls[0].endswith('/censored?page=1')
    assert result['ok'] is False and result['outcome'] == 'failed'
    assert 'layout_or_empty' in result['error']
    assert 'Invalid IPv6 URL' not in result['error']
    row = sources.get_source(source['id'])
    stats = json.loads(row['last_stats'])
    assert stats['stop_reason'] == 'list_layout'
    assert stats['stop_stage'] == 'list'
    assert stats['reasons'] == {'list_layout': 1}
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert stats['lists_scanned'] == 1 and stats['http_requests'] == 1
    assert stats.get('details_planned', 0) == 0 and stats.get('list_empty', 0) == 0
    assert 'unknown_result' not in stats.get('reasons', {})
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    round_stats = rounds[0][2]
    assert round_stats['outcome'] == 'failed'
    assert round_stats['stop_reason'] == 'list_layout'
    assert round_stats['reasons'] == {'list_layout': 1}
    assert {k: v for k, v in round_stats.items() if k != 'outcome'} == stats
    with db.session() as conn:
        assert conn.execute(
            'SELECT COUNT(*) FROM source_items WHERE source_id=?', (source['id'],)
        ).fetchone()[0] == 0
        assert conn.execute(
            'SELECT COUNT(*) FROM detail_pending WHERE source_id=?', (source['id'],)
        ).fetchone()[0] == 0
    item, body = _health_item(source['id'])
    assert item['status'] == 'failed' and item['last_result'] == 'failed'
    assert item['outcome'] == 'failed' and item['stop_reason'] == 'list_layout'
    assert item['diagnosis_group'] == 'structure_adaptation'
    assert '结构' in item['diagnosis_advice']
    assert '登录' not in (item['last_advice'] or '')
    assert body['summary']['counts']['failed'] == 1
    assert body['summary']['counts']['auth'] == 0


def test_all_bad_box_hrefs_are_list_layout_not_legal_empty(feed_env, monkeypatch) -> None:
    source = _feed_source('All bad hrefs')
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        page = _list_page(
            _bad_box('http://[bad', 'BAD-001'),
            _bad_box('http://javdb.com／evil/v/BBB222', 'BAD-002'),
        )
        return page.encode(), 'text/html', url

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 1 and calls[0].endswith('/censored?page=1')
    assert result['ok'] is False and result['outcome'] == 'failed'
    assert 'layout_or_empty' in result['error']
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'list_layout'
    assert stats['reasons'] == {'list_layout': 1}
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert stats['lists_scanned'] == 1 and stats['http_requests'] == 1
    assert stats.get('list_empty', 0) == 0
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['outcome'] == 'failed'
    assert rounds[0][2]['stop_reason'] == 'list_layout'
    with db.session() as conn:
        assert conn.execute(
            'SELECT COUNT(*) FROM source_items WHERE source_id=?', (source['id'],)
        ).fetchone()[0] == 0
    item, _ = _health_item(source['id'])
    assert item['status'] == 'failed' and item['diagnosis_group'] == 'structure_adaptation'
    assert '登录' not in (item['last_advice'] or '')


def test_mixed_bad_and_valid_boxes_keep_valid_item(feed_env, monkeypatch) -> None:
    source = _feed_source('Mixed bad and valid')
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if '/v/AAA111' in url:
            return VALID_DETAIL.encode(), 'text/html', url
        if 'page=1' in url:
            return _list_page(
                _bad_box('http://[bad', 'BAD-001'),
                NO_ID_BOX,
                VALID_BOX,
            ).encode(), 'text/html', url
        raise AssertionError(f'unexpected request: {url}')

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 2
    assert calls[0].endswith('/censored?page=1')
    assert calls[1].endswith('/v/AAA111')
    assert result['ok'] is True and result['outcome'] == 'ok_new'
    assert result['items'] == 1 and result['new'] == 1
    row = sources.get_source(source['id'])
    stats = json.loads(row['last_stats'])
    assert stats.get('list_layout', 0) == 0
    assert stats.get('stop_reason') is None and stats.get('reasons', {}) == {}
    assert stats['lists_scanned'] == 1 and stats['works_scanned'] == 1
    assert stats['works_unique'] == 1
    assert stats['details_planned'] == 1 and stats['details_attempted'] == 1
    assert stats['details_success'] == 1 and stats['details_failed'] == 0
    assert stats['http_requests'] == 2 and stats['detail_requests'] == 1
    with db.session() as conn:
        items = conn.execute(
            'SELECT infohash FROM source_items WHERE source_id=?', (source['id'],)
        ).fetchall()
        pending = conn.execute(
            'SELECT COUNT(*) FROM detail_pending WHERE source_id=?', (source['id'],)
        ).fetchone()[0]
    assert [r['infohash'] for r in items] == [HASH]
    assert pending == 0
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 1
    assert rounds[0][2]['outcome'] == 'ok_new'
    item, body = _health_item(source['id'])
    assert item['status'] == 'ok' and item['last_result'] == 'ok'
    assert body['summary']['healthy'] == 1


def test_later_page_bad_href_preserves_existing_ranks(feed_env, monkeypatch) -> None:
    source = _feed_source('Later page bad href', pages=2)
    repo.touch_site_ranks([('OLD-001', 0)], at=100, source_id=source['id'])
    with db.session() as conn:
        before_rows = [dict(r) for r in conn.execute(
            'SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key', (source['id'],)
        ).fetchall()]
        before_version = conn.execute(
            'SELECT rank_sample_version FROM sources WHERE id=?', (source['id'],)
        ).fetchone()[0]
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if 'page=2' in url:
            return _list_page(_bad_box('http://[bad')).encode(), 'text/html', url
        if 'page=1' in url:
            return _list_page(VALID_BOX).encode(), 'text/html', url
        raise AssertionError(f'unexpected request: {url}')

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 2
    assert calls[0].endswith('/censored?page=1')
    assert calls[1].endswith('/censored?page=2')
    assert result['ok'] is False and result['outcome'] == 'failed'
    assert '后页' in result['error'] and 'layout_or_empty' in result['error']
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'list_layout'
    assert stats['stop_stage'] == 'list'
    assert stats['reasons'] == {'list_layout': 1}
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert stats['lists_scanned'] == 2 and stats['http_requests'] == 2
    assert stats['details_planned'] == 0 and stats['details_attempted'] == 0
    assert stats['works_scanned'] == 0
    with db.session() as conn:
        after_rows = [dict(r) for r in conn.execute(
            'SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key', (source['id'],)
        ).fetchall()]
        after_version = conn.execute(
            'SELECT rank_sample_version FROM sources WHERE id=?', (source['id'],)
        ).fetchone()[0]
        item_count = conn.execute(
            'SELECT COUNT(*) FROM source_items WHERE source_id=?', (source['id'],)
        ).fetchone()[0]
    assert after_rows == before_rows
    assert after_version == before_version
    assert item_count == 0
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['outcome'] == 'failed'
    assert rounds[0][2]['stop_reason'] == 'list_layout'
    item, _ = _health_item(source['id'])
    assert item['status'] == 'failed' and item['diagnosis_group'] == 'structure_adaptation'


def test_legal_empty_and_skeleton_real_feed(feed_env, monkeypatch) -> None:
    empty = _feed_source('Legal empty real feed', path='/legal-empty')
    skeleton = _feed_source('Skeleton real feed', path='/skeleton')
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        if '/legal-empty' in url:
            return '<div class="movie-list">NO RESULTS</div>'.encode(), 'text/html', url
        if '/skeleton' in url:
            return SKELETON.encode(), 'text/html', url
        raise AssertionError(f'unexpected request: {url}')

    monkeypatch.setattr(sites.net, 'get', fake_get)
    empty_result = asyncio.run(feed.refresh_source(empty))
    assert empty_result['ok'] is True and empty_result['outcome'] == 'ok_legal_empty'
    empty_stats = json.loads(sources.get_source(empty['id'])['last_stats'])
    assert empty_stats['list_empty'] == 1 and empty_stats.get('list_layout', 0) == 0
    empty_rounds = _rounds(empty['id'])
    assert len(empty_rounds) == 1 and empty_rounds[0][1] == 1
    assert empty_rounds[0][2]['outcome'] == 'ok_legal_empty'
    empty_item, _ = _health_item(empty['id'])
    assert empty_item['status'] == 'ok_empty'
    assert empty_item['diagnosis_group'] == 'normal_empty'

    skeleton_result = asyncio.run(feed.refresh_source(skeleton))
    assert skeleton_result['ok'] is False and skeleton_result['outcome'] == 'failed'
    skeleton_stats = json.loads(sources.get_source(skeleton['id'])['last_stats'])
    assert skeleton_stats['stop_reason'] == 'list_layout'
    assert skeleton_stats['list_layout'] == 1 and skeleton_stats.get('list_empty', 0) == 0
    skeleton_rounds = _rounds(skeleton['id'])
    assert len(skeleton_rounds) == 1 and skeleton_rounds[0][1] == 0
    assert skeleton_rounds[0][2]['outcome'] == 'failed'
    skeleton_item, _ = _health_item(skeleton['id'])
    assert skeleton_item['status'] == 'failed'
    assert skeleton_item['diagnosis_group'] == 'structure_adaptation'
    assert len(calls) == 2
    assert calls[0].endswith('/legal-empty?page=1')
    assert calls[1].endswith('/skeleton?page=1')


@pytest.mark.parametrize(('status', 'outcome', 'reason', 'health_status'), [
    (401, 'blocked', 'auth_fail', 'auth'),
    (403, 'blocked', 'auth_fail', 'auth'),
    (503, 'failed', 'network_error', 'failed'),
], ids=['http-401', 'http-403', 'http-503'])
def test_list_http_errors_real_feed(feed_env, monkeypatch, status, outcome, reason, health_status) -> None:
    source = _feed_source(f'List HTTP {status}')
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        raise httpx.HTTPStatusError(
            'synthetic', request=httpx.Request('GET', url), response=httpx.Response(status)
        )

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 1 and calls[0].endswith('/censored?page=1')
    assert result['ok'] is False and result['outcome'] == outcome
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == reason
    assert stats['stop_stage'] == 'list'
    assert stats['reasons'] == {reason: 1}
    assert stats['lists_failed'] == 1 and stats['http_requests'] == 1
    assert stats.get('list_layout', 0) == 0
    assert stats.get('details_planned', 0) == 0
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['outcome'] == outcome
    assert rounds[0][2]['stop_reason'] == reason
    item, _ = _health_item(source['id'])
    assert item['status'] == health_status
    if reason == 'auth_fail':
        assert item['diagnosis_group'] == 'permission_rate_limit'
        assert '登录' in (item['last_advice'] or '')
        gate = cr.get_gate('javdb')
        assert gate and gate['reason'] == 'auth_fail'
    else:
        assert item['diagnosis_group'] == 'insufficient_data'
        assert '连接失败' in (item['last_advice'] or '')
        assert cr.get_gate('javdb') is None


def test_detail_permission_page_real_feed_unchanged(feed_env, monkeypatch) -> None:
    source = _feed_source('Detail permission page')
    calls: list[str] = []
    detail_login = (
        '<html><body><h2 class="title">登录</h2>'
        '<form action="/login"><input type="password" name="password">'
        '<button type="submit">登录</button></form></body></html>'
    )

    async def fake_get(url, **kwargs):
        calls.append(url)
        if '/v/AAA111' in url:
            return detail_login.encode(), 'text/html', url
        return _list_page(VALID_BOX).encode(), 'text/html', url

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(source))
    assert len(calls) == 2 and calls[1].endswith('/v/AAA111')
    assert result['ok'] is False and result['outcome'] == 'blocked'
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'detail_permission_denied'
    assert stats['stop_stage'] == 'detail'
    assert stats['reasons'] == {'detail_permission_denied': 1}
    assert stats['detail_permission_denied'] == 1
    assert stats['details_failed'] == 1 and stats['details_attempted'] == 1
    assert stats['stopped_early'] == 1 and stats['http_requests'] == 2
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['outcome'] == 'blocked'
    assert rounds[0][2]['stop_reason'] == 'detail_permission_denied'
    assert rounds[0][2]['stop_stage'] == 'detail'
    item, _ = _health_item(source['id'])
    assert item['status'] == 'auth' and item['diagnosis_group'] == 'permission_rate_limit'
    assert '登录' in (item['last_advice'] or '')
    gate = cr.get_gate('javdb')
    assert gate and gate['reason'] == 'detail_permission_denied'
    with db.session() as conn:
        assert conn.execute(
            'SELECT COUNT(*) FROM detail_pending WHERE source_id=?', (source['id'],)
        ).fetchone()[0] == 1


def test_bad_href_guard_does_not_swallow_unrelated_parse_error(monkeypatch) -> None:
    source, calls = _pages(monkeypatch, [
        '<div class="movie-list"><a class="box" href="/v/AAA111">'
        '<div class="video-title"><strong>BAD</strong></div></a></div>'
    ])

    def boom(_text):
        raise RuntimeError('unrelated parser failure')

    monkeypatch.setattr(numbering, 'normalize_query', boom)
    with pytest.raises(RuntimeError, match='unrelated parser failure'):
        asyncio.run(sites.fetch('javdb', source, stats_out={}))
    assert calls == ['list']


# ---- F1: HTTP 200 list login/permission page diagnostic-only tests ----
NAV_LOGIN = '<nav><a href="/login">登录</a></nav>'
F1_LOGIN_FORM = (
    '<html><body><h2 class="title">登录</h2>'
    '<form action="/login"><input type="password" name="password">'
    '<button type="submit">登录</button></form></body></html>'
)
F1_STRONG_PERMISSION = '<html><body><h2>請先登入</h2></body></html>'
F1_EMPTY_MARKER = '<div class="movie-list">NO RESULTS</div>'
F1_EMPTY_CONTAINER = '<div class="movie-list"></div>'
F1_SKELETON = '<div class="movie-list"><i></i></div>'
F1_VALID_LIST = _list_page(VALID_BOX)
F1_SEARCH_TEMPLATE = (
    '<html><body><form action="/search"><input name="q">'
    '<button type="submit">搜索</button></form><h1>维护中</h1></body></html>'
)
F1_FOOTER_LOGIN_TEMPLATE = (
    '<html><body><h1>维护中</h1><footer><form action="/login">'
    '<input type="password" name="password"><button>登录</button>'
    '</form></footer></body></html>'
)


def _capture_feed(monkeypatch, handler, source, *, all_sources=False):
    calls: list[str] = []
    headers: list[dict] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        headers.append(dict(kwargs.get('headers') or {}))
        return await handler(url, **kwargs)

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_all() if all_sources else feed.refresh_source(source))
    return result, calls, headers


@pytest.mark.parametrize(('case', 'page', 'cookie'), [
    ('login_form_anonymous', F1_LOGIN_FORM, ''),
    ('login_form_with_cookie', F1_LOGIN_FORM, 'sess=synthetic'),
    ('strong_permission_text', F1_STRONG_PERMISSION, ''),
    ('strong_access_restricted', '<html><body><p>访问受限</p></body></html>', ''),
], ids=['login-form-anonymous', 'login-form-cookie', 'strong-permission-text', 'strong-access-restricted'])
def test_list_strong_permission_page_is_diagnostic_only(
    feed_env, monkeypatch, case, page, cookie,
) -> None:
    monkeypatch.setattr(javdb_auth, 'stored_cookie', lambda: cookie)
    source = _feed_source(f'F1 {case}')

    async def handler(url, **kwargs):
        assert 'page=1' in url and '/v/' not in url
        return page.encode(), 'text/html', url

    result, calls, headers = _capture_feed(monkeypatch, handler, source)
    assert len(calls) == 1
    assert bool(headers[0].get('Cookie')) == bool(cookie)
    assert result['ok'] is False and result['outcome'] == 'failed'
    assert '登录或权限提示页' in result['error']
    assert '未重试匿名/自动登录' in result['error']
    assert 'layout_or_empty' not in result['error']
    assert '结构无法解析' not in result['error']

    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'list_layout'
    assert stats['stop_stage'] == 'list'
    assert stats['reasons'] == {'list_layout': 1}
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert stats['http_requests'] == 1 and stats.get('details_planned', 0) == 0
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['outcome'] == 'failed'
    assert rounds[0][2]['stop_reason'] == 'list_layout'
    assert cr.get_gate('javdb') is None

    item, body = _health_item(source['id'])
    assert item['status'] == 'failed' and item['last_result'] == 'failed'
    assert item['outcome'] == 'failed' and item['stop_reason'] == 'list_layout'
    assert item['diagnosis_group'] == 'permission_rate_limit'
    assert ('权限' in (item['diagnosis_advice'] or '')) or ('登录' in (item['diagnosis_advice'] or ''))
    assert '结构' not in (item['last_advice'] or '')
    assert body['summary']['counts']['failed'] == 1
    assert body['summary']['counts']['auth'] == 0
    assert body['summary']['gated'] == 0


@pytest.mark.parametrize(('case', 'page', 'outcome', 'diag', 'list_calls', 'detail_calls'), [
    ('nav_login_valid_list', NAV_LOGIN + F1_VALID_LIST, 'ok_new', 'new_results', 1, 1),
    ('nav_login_empty_marker', NAV_LOGIN + F1_EMPTY_MARKER, 'ok_legal_empty', 'normal_empty', 1, 0),
    ('nav_login_empty_container', NAV_LOGIN + F1_EMPTY_CONTAINER, 'ok_legal_empty', 'normal_empty', 1, 0),
    ('nav_login_skeleton', NAV_LOGIN + F1_SKELETON, 'failed', 'structure_adaptation', 1, 0),
    ('nav_login_template', NAV_LOGIN + '<h1>维护中</h1>', 'failed', 'structure_adaptation', 1, 0),
    ('login_form_with_valid_list', F1_LOGIN_FORM.replace('</body>', F1_VALID_LIST + '</body>'),
     'ok_new', 'new_results', 1, 1),
    ('search_form_template', F1_SEARCH_TEMPLATE, 'failed', 'structure_adaptation', 1, 0),
    ('footer_login_form_template', F1_FOOTER_LOGIN_TEMPLATE, 'failed', 'structure_adaptation', 1, 0),
    ('login_form_with_bad_href', F1_LOGIN_FORM.replace('</body>', _list_page(_bad_box('http://[bad')) + '</body>'),
     'failed', 'structure_adaptation', 1, 0),
    ('login_form_with_mixed_items',
     F1_LOGIN_FORM.replace('</body>', _list_page(_bad_box('http://[bad'), VALID_BOX) + '</body>'),
     'ok_new', 'new_results', 1, 1),
], ids=[
    'nav-login-valid-list', 'nav-login-empty-marker', 'nav-login-empty-container',
    'nav-login-skeleton', 'nav-login-template', 'login-form-with-valid-list',
    'search-form-template', 'footer-login-form-template', 'login-form-with-bad-href',
    'login-form-with-mixed-items',
])
def test_list_login_counterexamples_keep_existing_classification(
    feed_env, monkeypatch, case, page, outcome, diag, list_calls, detail_calls,
) -> None:
    source = _feed_source(f'F1 counterexample {case}')

    async def handler(url, **kwargs):
        if '/v/' in url:
            return VALID_DETAIL.encode(), 'text/html', url
        return page.encode(), 'text/html', url

    result, calls, _headers = _capture_feed(monkeypatch, handler, source)
    assert len([u for u in calls if '/v/' not in u]) == list_calls
    assert len([u for u in calls if '/v/' in u]) == detail_calls
    assert result['ok'] is (outcome in ('ok_new', 'ok_legal_empty'))
    assert result['outcome'] == outcome
    assert cr.get_gate('javdb') is None
    item, body = _health_item(source['id'])
    assert item['diagnosis_group'] == diag
    if diag == 'structure_adaptation':
        assert 'layout_or_empty' in result['error']
        assert '登录或权限提示页' not in result['error']
        assert item['status'] == 'failed'
        assert body['summary']['counts']['failed'] == 1
    elif outcome == 'ok_legal_empty':
        assert item['status'] == 'ok_empty'
        assert body['summary']['healthy'] == 1
    else:
        assert item['status'] == 'ok'
        assert body['summary']['healthy'] == 1


def test_list_page2_strong_login_diagnostic_preserves_existing_ranks(feed_env, monkeypatch) -> None:
    source = _feed_source('F1 page2 login', pages=2)
    repo.touch_site_ranks([('OLD-001', 0)], at=100, source_id=source['id'])
    with db.session() as conn:
        before_rows = [dict(r) for r in conn.execute(
            'SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key', (source['id'],)
        ).fetchall()]
        before_version = conn.execute(
            'SELECT rank_sample_version FROM sources WHERE id=?', (source['id'],)
        ).fetchone()[0]

    async def handler(url, **kwargs):
        if 'page=2' in url:
            return F1_LOGIN_FORM.encode(), 'text/html', url
        if 'page=1' in url:
            return F1_VALID_LIST.encode(), 'text/html', url
        raise AssertionError(f'unexpected request: {url}')

    result, calls, _headers = _capture_feed(monkeypatch, handler, source)
    assert len(calls) == 2
    assert calls[0].endswith('/censored?page=1') and calls[1].endswith('/censored?page=2')
    assert result['ok'] is False and result['outcome'] == 'failed'
    assert '后页' in result['error'] and '登录或权限提示页' in result['error']
    assert '保留上一轮完整榜位' in result['error']
    assert 'layout_or_empty' not in result['error']
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'list_layout' and stats['stop_stage'] == 'list'
    assert stats['list_layout'] == 1 and stats['lists_failed'] == 0
    assert stats['lists_scanned'] == 2 and stats['http_requests'] == 2
    assert stats['details_planned'] == 0 and stats['details_attempted'] == 0
    with db.session() as conn:
        after_rows = [dict(r) for r in conn.execute(
            'SELECT * FROM site_codes WHERE source_id=? ORDER BY code_key', (source['id'],)
        ).fetchall()]
        after_version = conn.execute(
            'SELECT rank_sample_version FROM sources WHERE id=?', (source['id'],)
        ).fetchone()[0]
        item_count = conn.execute(
            'SELECT COUNT(*) FROM source_items WHERE source_id=?', (source['id'],)
        ).fetchone()[0]
    assert after_rows == before_rows and after_version == before_version
    assert item_count == 0
    assert cr.get_gate('javdb') is None
    item, _ = _health_item(source['id'])
    assert item['status'] == 'failed'
    assert item['diagnosis_group'] == 'permission_rate_limit'
    assert item['stop_reason'] == 'list_layout'


@pytest.mark.parametrize('cookie', ['', 'sess=synthetic'], ids=['anonymous', 'logged-in'])
def test_list_two_sources_shared_gate_order_diagnostic_only(
    feed_env, monkeypatch, cookie,
) -> None:
    monkeypatch.setattr(javdb_auth, 'stored_cookie', lambda: cookie)
    a = _feed_source(f'F1 shared A {bool(cookie)}', path='/auth-a')
    b = _feed_source(f'F1 shared B {bool(cookie)}', path='/auth-b')

    async def handler(url, **kwargs):
        assert '/v/' not in url
        return F1_LOGIN_FORM.encode(), 'text/html', url

    result, calls, headers = _capture_feed(monkeypatch, handler, None, all_sources=True)
    assert len(calls) == 2
    assert '/auth-a?page=1' in calls[0] and '/auth-b?page=1' in calls[1]
    assert all(bool(h.get('Cookie')) == bool(cookie) for h in headers)
    assert cr.get_gate('javdb') is None
    assert len(result['results']) == 2
    for row in result['results']:
        assert row['ok'] is False and row['outcome'] == 'failed'
        assert row.get('skipped') is None
        assert '登录或权限提示页' in (row.get('error') or '')
    for source in (a, b):
        stats = json.loads(sources.get_source(source['id'])['last_stats'])
        assert stats['stop_reason'] == 'list_layout' and stats['list_layout'] == 1
        assert stats['http_requests'] == 1 and stats['lists_failed'] == 0
        rounds = _rounds(source['id'])
        assert len(rounds) == 1 and rounds[0][1] == 0
        assert rounds[0][2]['outcome'] == 'failed'
        item, body = _health_item(source['id'])
        assert item['status'] == 'failed' and item['stop_reason'] == 'list_layout'
        assert item['diagnosis_group'] == 'permission_rate_limit'
        assert body['summary']['counts']['failed'] == 2
        assert body['summary']['counts']['auth'] == 0
        assert body['summary']['gated'] == 0


@pytest.mark.parametrize('raw,expected', [
    (None, 1), ('', 1), (0, 1), (-3, 1), (True, 1), (False, 1),
    ([], 1), ({}, 1), ('2', 2), (2.9, 2), (25, 20),
])
def test_javdb_pages_config_int_preserves_legacy_coercion(raw, expected) -> None:
    assert sites_javdb._javdb_config_int({'pages': raw}, 'pages', 1, 1, 20) == expected


@pytest.mark.parametrize('raw,expected', [
    (None, 60), ('', 60), (0, 60), (-3, 1), (True, 1), (False, 60),
    ([], 60), ({}, 60), ('2', 2), (2.9, 2), (250, 200),
])
def test_javdb_max_details_config_int_preserves_legacy_coercion(raw, expected) -> None:
    assert sites_javdb._javdb_config_int({'max_details': raw}, 'max_details', 60, 1, 200) == expected


@pytest.mark.parametrize('key,raw', [
    ('pages', 'bad'), ('pages', '2.5'), ('pages', ['2']), ('pages', {'n': 2}),
    ('pages', float('nan')), ('pages', float('inf')), ('pages', float('-inf')),
    ('max_details', 'bad'), ('max_details', '2.5'), ('max_details', ['2']),
    ('max_details', {'n': 2}), ('max_details', float('nan')), ('max_details', float('inf')),
])
def test_javdb_config_int_raises_typed_config_stop_without_raw_leak(key, raw) -> None:
    with pytest.raises(cr.CollectorStop) as caught:
        sites_javdb._javdb_config_int({key: raw}, key, 1, 1, 20)
    exc = caught.value
    assert exc.reason == 'unknown_result' and exc.stage == 'config'
    assert str(exc) == sites_javdb.JAVDB_CONFIG_MESSAGES[key]
    assert cr.classify_exception(exc) == ('unknown_result', 0)


@pytest.mark.parametrize('key,raw', [
    ('pages', 'bad'), ('pages', ['2']), ('max_details', '2.5'), ('max_details', {'n': 2}),
])
def test_bad_pages_max_details_fails_before_request_with_config_advice(feed_env, monkeypatch, key, raw) -> None:
    source = _feed_source('Bad config ' + key)
    with db.session() as conn:
        conn.execute('UPDATE sources SET params=? WHERE id=?', (
            json.dumps({'scope': 'censored', 'pages': 1, 'max_details': 1, key: raw}, ensure_ascii=False),
            source['id'],
        ))
    before_params = dict(sources.get_source(source['id'])['params'])
    calls: list[str] = []

    async def fake_get(url, **kwargs):
        calls.append(url)
        return _list_page(VALID_BOX).encode(), 'text/html', url

    monkeypatch.setattr(sites.net, 'get', fake_get)
    result = asyncio.run(feed.refresh_source(sources.get_source(source['id'])))
    assert calls == []
    assert result['ok'] is False and result['outcome'] == 'failed'
    expected_msg = sites_javdb.JAVDB_CONFIG_MESSAGES[key]
    expected_advice = sites_javdb.JAVDB_CONFIG_ADVICES[key]
    assert result['error'] == expected_msg
    stats = json.loads(sources.get_source(source['id'])['last_stats'])
    assert stats['stop_reason'] == 'unknown_result' and stats['stop_stage'] == 'config'
    assert stats['reasons'] == {'unknown_result': 1}
    assert stats.get('http_requests', 0) == 0 and stats.get('list_layout', 0) == 0
    assert cr.get_gate('javdb') is None
    rounds = _rounds(source['id'])
    assert len(rounds) == 1 and rounds[0][1] == 0
    assert rounds[0][2]['stop_stage'] == 'config' and rounds[0][2]['stop_reason'] == 'unknown_result'
    item, _ = _health_item(source['id'])
    assert item['status'] == 'failed' and item['diagnosis_group'] == 'insufficient_data'
    assert item['diagnosis_advice'] == expected_advice
    assert item['last_advice'] == expected_advice
    assert '本次未发起请求' in item['diagnosis_advice']
    assert item['last_error'] == expected_msg
    for leak in ('invalid literal', 'int() argument', 'cannot convert', "'bad'", "'2.5'", "['2']", "{'n'"):
        assert leak not in (item['last_error'] or '')
    assert dict(sources.get_source(source['id'])['params']) == before_params
