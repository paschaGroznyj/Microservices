import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app import bot, media
from app.api.max_client import MaxClient


def run(coro):
    return asyncio.run(coro)


def attachment(name='photo.jpg', kind='image', url=None):
    return {'type': kind, 'filename': name,
            'payload': {'url': url or f'https://cdn.example/{name}'}}


def update(current=None, original=None, text='compare these', link_type='reply',
           group=False, nested=False):
    msg = {
        'sender': {'user_id': 7, 'first_name': 'Alice'},
        'recipient': {'chat_id': 123, 'chat_type': 'chat' if group else 'dialog'},
        'body': {'mid': 'current', 'text': text, 'attachments': current or []},
    }
    if original is not None:
        msg['link'] = {'type': link_type, 'sender': {'user_id': 99},
                       'message': {'body': original} if nested else original}
    return {'update_type': 'message_created', 'message': msg}


@pytest.fixture
def service(monkeypatch):
    state = SimpleNamespace(events=[], queued=[], uploads=[], lookups=[],
                            downloads=[], original={}, lookup_status=200,
                            files={}, fail_upload=False)
    real_client = httpx.AsyncClient

    def respond(request):
        url = str(request.url)
        if request.url.host == 'cdn.example':
            state.events.append('download')
            state.downloads.append(url)
            content = state.files.get(url, request.url.path.encode())
            if isinstance(content, Exception):
                raise content
            return httpx.Response(200, content=content)
        if request.method == 'GET' and request.url.path.startswith('/messages/'):
            state.events.append('lookup')
            state.lookups.append(request)
            return httpx.Response(state.lookup_status, json=state.original)
        if request.url.path == '/send_message':
            import json
            payload = json.loads(request.content)
            state.events.append('dispatch')
            state.queued.append(payload)
            return httpx.Response(200, json={})
        if request.url.path == '/web/upload_files':
            state.events.append('upload')
            state.uploads.append(request)
            return httpx.Response(503 if state.fail_upload else 200, json={})
        raise AssertionError(f'Unexpected request: {request.method} {url}')

    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, 'AsyncClient',
                        lambda **kwargs: real_client(transport=transport, **kwargs))
    state.client = MaxClient('test-token', base_url='https://max.example')
    monkeypatch.setattr(bot, 'client', state.client)
    monkeypatch.setattr(bot, 'track_member', Mock())
    for name in ('_consume_apikey', '_consume_setname', '_consume_alarmedit'):
        monkeypatch.setattr(bot, name, AsyncMock(return_value=False))
    monkeypatch.setattr(bot, 'is_allowed', AsyncMock(return_value=True))
    monkeypatch.setattr(bot, 'ensure_session', AsyncMock(return_value='session-uuid'))
    monkeypatch.setattr(bot, 'touch_session_title', AsyncMock())
    monkeypatch.setattr(bot, 'get_chat_settings', AsyncMock(return_value={'trigger_mode': 'mention'}))
    monkeypatch.setattr(bot, '_send_thinking', AsyncMock())
    monkeypatch.setattr(bot, '_thinking_messages', {})
    monkeypatch.setattr(bot, '_bot_id', 99)
    monkeypatch.setattr(bot, '_bot_name', '')
    monkeypatch.setattr(bot, '_bot_username', 'ourbot')
    monkeypatch.setattr(bot, 'buffer_push', AsyncMock())
    monkeypatch.setattr(bot, '_album', media.AlbumBuffer(debounce=0.001))

    async def handle(event):
        try:
            await bot.handle_update(event)
            await asyncio.sleep(0.02)
        finally:
            await state.client.close()

    state.handle = lambda event: run(handle(event))
    return state


def uploaded_content(service):
    return service.uploads[0].content


@pytest.mark.parametrize('nested', [False, True])
def test_reply_files_and_text_use_real_dispatch_and_upload(service, nested):
    service.handle(update([attachment('current.pdf', 'file')],
                          {'mid': 'original', 'text': 'original caption',
                           'attachments': [attachment('original.jpg'),
                                           attachment('original.pdf', 'file')]},
                          nested=nested))
    assert service.events == ['download'] * 3 + ['dispatch', 'upload']
    assert len(service.queued) == len(service.uploads) == 1
    payload = service.queued[0]
    assert payload['message'].startswith('compare these\n\n')
    assert payload['message'].endswith('original caption')
    assert payload['has_files'] is True
    assert payload['chat_id'] == 'session-uuid'
    assert payload['max_chat_id'] == '123'
    assert payload['gateway_target'] == 'max'
    multipart = uploaded_content(service)
    assert multipart.index(b'current.pdf') < multipart.index(b'original.jpg')
    assert b'original.pdf' in multipart
    for field in ('message_id', 'chat_id', 'user_id'):
        value = payload[field] if field != 'user_id' else 7
        assert str(value).encode() in multipart
    assert not service.lookups


def test_reply_only_media_not_lost_when_current_is_text(service):
    service.handle(update(original={'text': None, 'attachments': [attachment()]}))
    assert service.queued[0]['message'] == 'compare these'
    assert service.queued[0]['has_files'] is True
    assert len(service.uploads) == 1


def test_reply_text_without_files(service):
    service.handle(update(original={'text': 'quoted text', 'attachments': []}))
    assert service.events == ['dispatch']
    assert service.queued[0]['message'].endswith('quoted text')
    assert not service.queued[0]['has_files']


def test_forward_does_not_gain_reply_context_or_lookup(service):
    service.handle(update([attachment('current.jpg')], {'mid': 'original'},
                          link_type='forward'))
    assert not service.lookups
    assert service.queued[0]['message'] == 'compare these'
    assert len(service.downloads) == 1


def test_current_album_path_is_retained(service):
    service.handle(update([attachment('current.jpg')]))
    assert service.events == ['download', 'dispatch', 'upload']
    assert service.queued[0]['message'] == 'compare these'


def test_incomplete_reply_fetches_by_mid_with_bot_authorization(service):
    service.original = {'recipient': {'chat_id': 123},
                        'body': {'mid': 'original', 'text': 'fetched caption',
                                 'attachments': [attachment()]},
                        'link': {'type': 'reply', 'message': {
                            'text': 'never recurse', 'attachments': [attachment('nested.pdf')]}}}
    service.handle(update(original={'mid': 'original'}))
    request = service.lookups[0]
    assert str(request.url) == 'https://max.example/messages/original'
    assert request.headers['Authorization'] == 'test-token'
    assert len(service.lookups) == 1
    assert service.events == ['lookup', 'download', 'dispatch', 'upload']
    assert service.queued[0]['message'].endswith('fetched caption')
    assert b'nested.pdf' not in uploaded_content(service)


def test_url_less_reply_attachment_can_be_refreshed(service):
    service.original = {'body': {'mid': 'original', 'text': 'caption',
                                 'attachments': [attachment('refreshed.pdf', 'file')]}}
    service.handle(update(original={'mid': 'original', 'text': 'caption',
                                    'attachments': [{'type': 'file', 'payload': {'token': 'token'}}]}))
    assert len(service.lookups) == 1
    assert b'refreshed.pdf' in uploaded_content(service)


@pytest.mark.parametrize('status', [403, 404, 500])
def test_lookup_failure_retains_inline_text_and_current_media(service, status):
    service.lookup_status = status
    service.handle(update([attachment('current.pdf', 'file')],
                          {'mid': 'original', 'text': 'inline caption'}))
    assert service.queued[0]['message'].endswith('inline caption')
    assert service.queued[0]['has_files']
    assert b'current.pdf' in uploaded_content(service)


@pytest.mark.parametrize('original', [
    {'recipient': {'chat_id': 456}, 'body': {'mid': 'original', 'text': 'wrong chat'}},
    {'body': {'mid': 'wrong-mid', 'text': 'wrong message'}},
    [],
])
def test_lookup_does_not_import_wrong_message(service, original):
    service.original = original
    service.handle(update(original={'mid': 'original', 'text': 'inline'}))
    assert service.queued[0]['message'].endswith('inline')
    assert not service.uploads


def test_cross_chat_lookup_is_not_attempted(service):
    event = update(original={'mid': 'original'})
    event['message']['link']['chat_id'] = 456
    service.handle(event)
    assert not service.lookups
    assert service.queued[0]['message'] == 'compare these'


@pytest.mark.parametrize('denied', ['allowlist', 'mention', 'apikey', 'name', 'alarm'])
def test_no_reply_lookup_or_download_before_routing_approval(service, monkeypatch, denied):
    if denied == 'allowlist':
        bot.is_allowed.return_value = False
        service.client.send_message = AsyncMock()
    elif denied in ('apikey', 'name', 'alarm'):
        attr = {'apikey': '_consume_apikey', 'name': '_consume_setname',
                'alarm': '_consume_alarmedit'}[denied]
        getattr(bot, attr).return_value = True
    event = update(original={'mid': 'original'}, group=True)
    event['message']['link']['sender']['user_id'] = 88
    service.handle(event)
    assert service.events == []
    assert not service.queued


@pytest.mark.parametrize('sender_location', ['link', 'message'])
def test_reply_to_bot_preserves_group_mention_routing(service, sender_location):
    event = update(original={'text': 'caption', 'attachments': [attachment()]}, group=True)
    if sender_location == 'message':
        event['message']['link']['message']['sender'] = event['message']['link'].pop('sender')
    service.handle(event)
    assert len(service.queued) == 1
    bot.buffer_push.assert_awaited_once_with(123, 'Alice', 'compare these')


def test_original_text_does_not_trigger_group_mention(service):
    event = update(original={'text': '@ourbot', 'attachments': [attachment()]}, group=True)
    event['message']['link']['sender']['user_id'] = 88
    service.handle(event)
    assert service.events == []


def test_current_mention_of_bot_still_routes_reply_to_other_user(service):
    event = update(original={'text': 'caption', 'attachments': [attachment()]},
                   text='@ourbot compare', group=True)
    event['message']['link']['sender']['user_id'] = 88
    service.handle(event)
    assert service.queued[0]['message'].startswith('@ourbot compare')


def test_combined_limit_prioritizes_current_attachments(service, monkeypatch):
    monkeypatch.setattr(media, 'MAX_ITEMS', 3)
    service.handle(update([attachment('current1.jpg'), attachment('current2.jpg')],
                          {'text': 'caption', 'attachments': [attachment(f'old{i}.jpg') for i in range(8)]}))
    assert len(service.downloads) == 3
    multipart = uploaded_content(service)
    assert b'current1.jpg' in multipart and b'current2.jpg' in multipart
    assert b'old0.jpg' in multipart and b'old1.jpg' not in multipart


def test_url_and_content_dedup_across_current_and_reply(service):
    same = attachment('current.jpg')
    renamed = attachment('renamed.jpg')
    service.files[same['payload']['url']] = b'identical image'
    service.files[renamed['payload']['url']] = b'identical image'
    service.handle(update([same], {'text': 'caption', 'attachments': [same, renamed, attachment('unique.pdf')]}))
    assert len(service.downloads) == 3
    multipart = uploaded_content(service)
    assert multipart.count(b'filename=') == 2
    assert b'current.jpg' in multipart and b'unique.pdf' in multipart
    assert b'renamed.jpg' not in multipart


def test_failed_or_malformed_reply_files_do_not_drop_current(service, monkeypatch):
    monkeypatch.setattr(media, 'DOWNLOAD_RETRIES', 1)
    monkeypatch.setattr(media.asyncio, 'sleep', AsyncMock())
    service.files['https://cdn.example/broken.pdf'] = httpx.ConnectError('offline')
    service.handle(update([attachment('current.jpg')],
                          {'text': 'caption', 'attachments': [None, 'invalid',
                           {'type': 'file', 'payload': 'invalid'},
                           attachment('broken.pdf'), attachment('valid.pdf', 'file')]}))
    assert service.queued[0]['has_files']
    assert b'current.jpg' in uploaded_content(service)
    assert b'valid.pdf' in uploaded_content(service)


def test_size_limit_applies_to_streamed_and_declared_reply_files(service, monkeypatch):
    monkeypatch.setattr(media, 'MAX_FILE_SIZE', 20)
    service.files['https://cdn.example/huge.jpg'] = b'x' * 21
    declared = attachment('declared.pdf', 'file')
    declared['size'] = 21
    service.handle(update([attachment('ok.jpg')], {'text': 'caption', 'attachments': [
        attachment('huge.jpg'), declared, attachment('good.pdf', 'file')]}))
    assert 'https://cdn.example/declared.pdf' not in service.downloads
    multipart = uploaded_content(service)
    assert b'huge.jpg' not in multipart and b'declared.pdf' not in multipart
    assert b'ok.jpg' in multipart and b'good.pdf' in multipart


def test_all_reply_downloads_fail_but_reply_text_is_dispatched(service, monkeypatch):
    monkeypatch.setattr(media, 'download_attachment', AsyncMock(return_value=None))
    service.handle(update(original={'text': 'caption survives', 'attachments': [attachment()]}))
    assert not service.uploads
    assert service.queued[0]['message'].endswith('caption survives')
    assert not service.queued[0]['has_files']


def test_upload_failure_does_not_raise_from_handle_update(service):
    service.fail_upload = True
    service.handle(update(original={'text': 'caption', 'attachments': [attachment()]}))
    assert service.events[-2:] == ['dispatch', 'upload']


def test_reply_context_is_bounded_and_inputs_are_not_mutated(service, monkeypatch):
    monkeypatch.setattr(media, 'MAX_REPLY_TEXT', 12)
    event = update(original={'text': 'x' * 100, 'attachments': []})
    service.handle(event)
    assert service.queued[0]['message'].endswith('x' * 12)
    assert not service.queued[0]['message'].endswith('x' * 13)
    assert event['message']['body']['text'] == 'compare these'
    assert len(event['message']['link']['message']['text']) == 100


def test_album_and_dispatch_merge_deduplicate_items(monkeypatch):
    item = {'file_b64': base64.b64encode(b'photo').decode(), 'file_name': 'photo.jpg', 'kind': 'image'}
    duplicate = {**item, 'file_name': 'copy.jpg'}
    flushed = AsyncMock()

    async def scenario():
        album = media.AlbumBuffer(debounce=0.001)
        info = {'text': 'caption', 'user_id': 7, 'username': 'Alice', 'message_id': 'mid'}
        await album.add(123, info, [item], flushed)
        await album.add(123, info, [duplicate], flushed)
        await asyncio.sleep(0.02)

    run(scenario())
    flushed.assert_awaited_once_with(123, 'caption', 7, 'Alice', 'mid', [item])
    assert media.merge_items([item], [duplicate]) == [item]


def test_inline_reply_does_not_follow_its_own_link(service):
    original = {'text': 'direct caption', 'attachments': [attachment('direct.jpg')],
                'link': {'type': 'reply', 'message': {
                    'text': 'nested caption', 'attachments': [attachment('nested.jpg')]}}}
    service.handle(update(original=original))
    assert not service.lookups
    assert len(service.downloads) == 1
    assert service.queued[0]['message'].endswith('direct caption')
    assert b'nested.jpg' not in uploaded_content(service)


def test_attachment_only_reply_can_deliver_original_text(service):
    service.handle(update([attachment('current.jpg')],
                          {'text': 'original caption', 'attachments': [attachment('old.jpg')]},
                          text=''))
    assert service.queued[0]['message'].endswith('original caption')
    assert len(service.downloads) == 2


def test_separate_reply_requests_do_not_share_chat_album_context(service):
    async def scenario():
        try:
            for name in ('one', 'two'):
                await bot.handle_update(update(original={
                    'text': name, 'attachments': [attachment(f'{name}.jpg')]}))
        finally:
            await service.client.close()

    run(scenario())
    assert len(service.queued) == len(service.uploads) == 2
    assert service.queued[0]['message'].endswith('one')
    assert service.queued[1]['message'].endswith('two')
    assert b'two.jpg' not in service.uploads[0].content
    assert b'one.jpg' not in service.uploads[1].content


def test_malformed_attachment_type_does_not_break_reply_resolution(service):
    service.handle(update([attachment('current.jpg')], {
        'mid': 'original', 'text': 'caption', 'attachments': [
            {'type': [], 'payload': {}}, attachment('valid.jpg')]}))
    assert service.queued[0]['has_files']
    assert not service.lookups
    assert b'current.jpg' in uploaded_content(service)
    assert b'valid.jpg' in uploaded_content(service)


def test_lookup_transport_failure_preserves_current_text(service, monkeypatch):
    monkeypatch.setattr(service.client, 'get_message', AsyncMock(side_effect=httpx.ConnectError('offline')))
    service.handle(update(original={'mid': 'original'}))
    assert service.queued[0]['message'] == 'compare these'
    assert not service.queued[0]['has_files']
