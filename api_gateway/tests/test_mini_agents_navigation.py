"""Execute unchanged navigation/send methods with deterministic async boundaries in Node."""
import os
os.environ['OPENBLAS_NUM_THREADS'] = '1'

import json
from pathlib import Path
import shutil
import subprocess

import pytest


JS = Path(__file__).parents[1] / 'static/js'


def method(source, signature):
    body = source.split('    ' + signature + ' {', 1)[1]
    return body.split('\n    }\n', 1)[0]


HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;
const METHODS = __METHODS__;
global.HISTORY_PAGE = 40;
global.crypto = require('node:crypto').webcrypto;
global._fm = () => {};
global.window = {getSelection:()=>null};
global.localStorage = {getItem: () => '1'};
const timers = new Map();
let timerId = 0;
global.setTimeout = fn => {timers.set(++timerId, fn); return timerId;};
global.clearTimeout = id => timers.delete(id);
function flushTimers() {
    const pending = [...timers.values()];
    timers.clear();
    pending.forEach(fn => fn());
}
vm.runInThisContext(__SKELETON__);
vm.runInThisContext(__DRAFTS__);
const classes = {add(){}, remove(){}, toggle(){}};
global.document = {
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => [],
};
function deferred() {
    let resolve, reject;
    const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
    return {promise, resolve, reject};
}
async function tick() {for (let i = 0; i < 12; i++) await Promise.resolve();}
function makeApp(current = null) {
    timers.clear();
    const messages = {
        classList: classes, isConnected: true, firstElementChild: null,
        set innerHTML(html) {
            this.firstElementChild = html.includes('sk-wrap') ? {
                remove: () => {this.firstElementChild = null;}
            } : null;
        },
        querySelector() {return this.firstElementChild;},
    };
    const box = {
        inert: false, field: {tagName: 'TEXTAREA', value: ''},
        querySelector(sel) {return sel === '#message-input' ? this.field : null;},
        querySelectorAll() {return [];},
    };
    const app = {
        currentChat: current, currentTab: 'agent', chats: [],
        _miniNavigationVersion: 0, _runState: 'idle', subagentStates: {},
        _inputDrafts: {}, _chatStatuses: {}, streams: {}, history: [],
        restored: [], connected: [], statusRestored: [], reattached: [],
        sent: [], uploads: [], marked: [], modes: [], polling: [], added: [],
        box, messages, fileList: [],
        getInputContainer: () => box, getMessagesContainer: () => messages,
        getInputText: () => box.field.tagName === 'TEXTAREA' ? box.field.value : box.field.innerHTML,
        hasAttachedFiles() {return this.fileList.length > 0;},
        _collectPastedFiles: () => [], isAgentAvailable: () => true,
        _inputDraftKey: new Function('chatId', METHODS.key),
        _saveInputDraft: new Function('chatId', METHODS.save),
        _restoreInputDraft: new Function('chatId', METHODS.restore),
        _clearInputDraft: new Function('chatId', METHODS.clear),
        setInputText(field, text) {if(field.tagName==='TEXTAREA')field.value = text;else field.innerHTML=text;},
        clearInput(field) {if(field.tagName==='TEXTAREA')field.value = '';else field.innerHTML='';},
        switchTab() {}, _resetNoToolsWarn() {}, _getStream() {return null;},
        _setSendButtonMode(mode) {this.modes.push(mode);},
        _ensureStream(id) {return this.streams[id] ||= {};},
        _hardResetStreamState(id) {this._ensureStream(id).turnEpoch = 1;},
        _markChatRunning(id, on) {this.marked.push([id, on]);},
        renderChats() {}, renderMessages() {}, _initHistoryScrollLoader() {},
        renderMessageInput() {box.field = {tagName: 'TEXTAREA', value: ''}; return Promise.resolve();},
        loadMessages(id) {
            const pending = deferred();
            this.history.push({id, ...pending});
            return pending.promise;
        },
        loadMessagesAround(id) {return this.loadMessages(id);},
        connectWebSocket(id) {this.connected.push(id);},
        _updateMainStatus(text) {this.statusRestored.push(text);},
        _restoreSubagentStatuses(state) {this.restored.push(state);},
        _reattachBackgroundStream(id) {this.reattached.push(id);},
        _restoreRunningUI(id) {this.restored.push(id); return Promise.resolve();},
        _waitForWS() {return this.wsGate?.promise || Promise.resolve();},
        addMessage(msg) {this.added.push([this.currentChat, msg]);},
        _scrollToUserMessageAndReserve() {}, _showNoToolsHint() {},
        _startStatusPolling(id) {this.polling.push(id);},
        _updateActiveRequestsUI() {}, _applyPackedUserMessage() {},
        showToast() {},
        openChat: new AsyncFunction('chatId', 'opts = {}', METHODS.open),
        sendMessage: new AsyncFunction('customText = null', 'pollAnswer = null', METHODS.send),
        _allocateSidebarChat: new AsyncFunction("preview = 'Новый чат'", 'proposal = null', METHODS.allocate),
        generateChatId: () => 'allocated', order: [],
    };
    window.FileAttach = {
        getFiles: () => app.fileList,
        getFilesMeta: () => app.fileList.map(f => ({name: f.name})),
        getPreviewItems: () => [], clear() {app.fileList=[];}, moveTo() {},
        upload(id, msgId, opts) {
            app.uploads.push({id, msgId, opts});
            return app.uploadGate?.promise || Promise.resolve({ok: true});
        },
    };
    window.UploadProgress = {track: () => ({progress(){}, sent(){}, done(){}, fail(){}})};
    window.QueryMode = {isModel: () => false, get: () => 'agent'};
    window.TaskHint = {consume(id) {app.taskChat = id; return [];}};
    global.fetch = async (url, opts) => {
        if (url === '/api/chats/new') {
            app.order.push('new');
            const proposal = JSON.parse(opts.body);
            if (app.allocationGate) await app.allocationGate.promise;
            return {ok: true, json: async () => ({chat_id: proposal.chat_id, mini_agent_type: 'mint', mini_agent_name: 'Aeon'})};
        }
        assert.equal(url, '/api/chats/send_message');
        app.order.push('send');
        app.sent.push(JSON.parse(opts.body));
        if (app.responseGate) await app.responseGate.promise;
        return {clone: () => ({json: async () => {
            if (app.jsonGate) await app.jsonGate.promise;
            return {request_id: 'request-A'};
        }})};
    };
    return app;
}
async function navigate(app, id) {
    const opening = app.openChat(id);
    app.history.at(-1).resolve();
    await opening;
}
function unchangedComposer(app, field, text, modes) {
    assert.equal(app.box.field, field);
    assert.equal(field.value, text);
    assert.deepEqual(app.modes, modes);
}
async function run(scenario) {
    if (scenario.startsWith('history')) {
        const app = makeApp();
        app._inputDrafts = {A: 'draft-A', B: 'draft-B'};
        app._chatStatuses = {A: {main: 'status-A'}, B: {main: 'status-B'}};
        const first = app.openChat('A', scenario.includes('target') ? {targetMessageId: 'message'} : {});
        assert.equal(app.box.field.value, 'draft-A');
        const second = app.openChat('B');
        const bField = app.box.field;
        assert.equal(bField.value, 'draft-B');
        assert.equal(app._inputDrafts.A, 'draft-A');
        if (scenario.includes('aba')) {
            const third = app.openChat('A');
            flushTimers();
            const skeleton = app.messages.firstElementChild;
            assert.ok(skeleton);
            app.history[0].resolve();
            await first;
            assert.equal(app.messages.firstElementChild, skeleton, 'old A must not remove new A skeleton');
            assert.deepEqual(app.restored, []);
            assert.deepEqual(app.connected, []);
            assert.deepEqual(app.statusRestored, []);
            app.box.field.value = 'new A typing';
            app.history[1].resolve();
            await second;
            assert.equal(app.box.field.value, 'new A typing');
            app.history[2].resolve();
            await third;
            assert.equal(app.box.field.value, 'new A typing', 'history must not overwrite live typing');
            assert.deepEqual(app.restored, ['A']);
            assert.deepEqual(app.statusRestored, ['status-A']);
            assert.equal(app._inputDrafts.B, 'draft-B');
        } else if (scenario.includes('old-first')) {
            flushTimers();
            const skeleton = app.messages.firstElementChild;
            app.history[0].resolve();
            await first;
            assert.equal(app.messages.firstElementChild, skeleton, 'old A must not remove B skeleton');
            assert.deepEqual(app.restored, []);
            assert.deepEqual(app.connected, []);
            assert.deepEqual(app.statusRestored, []);
            assert.equal(bField.value, 'draft-B');
            app.history[1].resolve();
            await second;
            assert.deepEqual(app.restored, ['B']);
        } else {
            app.history[1].resolve();
            await second;
            bField.value = 'B typing';
            const modes = [...app.modes];
            app.history[0].resolve();
            await first;
            unchangedComposer(app, bField, 'B typing', modes);
            assert.deepEqual(app.restored, ['B']);
            assert.deepEqual(app.statusRestored, ['status-B']);
            assert.deepEqual(app.reattached, ['B']);
        }
        assert.equal(app.messages.firstElementChild, null);
    } else if (scenario === 'status-aba') {
        const app = makeApp('A');
        const gate = deferred();
        const status = new AsyncFunction('chatId', 'savedState = null', METHODS.status);
        global.fetch = async () => {await gate.promise; return {ok: true, json: async () => ({running: false})};};
        const old = status.call(app, 'A');
        await navigate(app, 'B');
        await navigate(app, 'A');
        app._runState = 'running';
        app._activeRequestId = 'new-A-request';
        const modes = [...app.modes];
        gate.resolve();
        await old;
        assert.equal(app._runState, 'running');
        assert.equal(app._activeRequestId, 'new-A-request');
        assert.deepEqual(app.modes, modes);
    } else if (scenario.startsWith('send-')) {
        const app = makeApp('A');
        if(scenario.includes('contenteditable')) app.box.field={tagName:'DIV',innerHTML:'original A'};
        else app.box.field.value = 'original A';
        app.chats = [{id: 'A'}, {id: 'B'}];
        const upload = scenario.includes('upload');
        if (upload) {app.fileList = [{name: 'notes.txt'}]; app.uploadGate = deferred();}
        else app.wsGate = deferred();
        const sending = app.sendMessage();
        if (upload) {await tick(); assert.equal(app.uploads.length, 1); assert.equal(app.uploads[0].id, 'A');}
        await navigate(app, 'B');
        if (scenario.includes('aba')) await navigate(app, 'A');
        app.box.field.value = 'new navigation draft';
        app._runState = 'running';
        app._activeRequestId = 'new-request';
        const field = app.box.field, modes = [...app.modes];
        if (upload) app.uploadGate.resolve({ok: true}); else app.wsGate.resolve();
        await sending;
        assert.equal(app.sent.length, 1, 'submitted message continues in background exactly once');
        assert.equal(app.sent[0].chat_id, 'A');
        assert.equal(app.sent[0].message, 'original A');
        if(upload) {assert.equal(app.uploads.length,1);assert.equal(app.uploads[0].id,'A');assert.equal(app.uploads[0].opts.files[0].name,'notes.txt');assert.equal(app.fileList.length,0);}
        assert.equal(app.marked.some(([id,on])=>id==='A' && on===false), false, 'navigation must not clear original running flag');
        if (!upload) assert.deepEqual(app.uploads, []);
        unchangedComposer(app, field, 'new navigation draft', modes);
        assert.equal(app._runState, 'running');
        assert.equal(app._activeRequestId, 'new-request');
        assert.notEqual(app._inputDrafts.A, 'original A', 'submitted text must not be resurrected');
        assert.equal(app._sendingInFlightChat, null);
        if (!scenario.includes('aba')) {
            await navigate(app, 'A');
            assert.equal(app.box.field.value, '', 'submitted text stays cleared in A');
        }
    } else if (scenario.startsWith('first-')) {
        const app = makeApp();
        const contenteditable=scenario.includes('contenteditable');
        if(contenteditable) app.box.field={tagName:'DIV',innerHTML:'first message'};
        else app.box.field.value = 'first message';
        if (scenario.startsWith('first-open-canceled')) {
            const gate = deferred();
            app.renderMessageInput = () => {
                app.box.field = contenteditable ? {tagName:'DIV',innerHTML:''} : {tagName: 'TEXTAREA', value: ''};
                return gate.promise;
            };
            const sending = app.sendMessage();
            await tick();
            assert.equal(app.currentChat, 'allocated');
            const newer = app.openChat('B');
            app.box.field.value = 'B input';
            app.history.at(-1).resolve();
            gate.resolve();
            await Promise.all([sending, newer]);
            assert.equal(app.box.field.value, 'B input');
            assert.deepEqual(app.sent, []);
            assert.deepEqual(app.added, []);
            if(contenteditable) assert.deepEqual(app._inputDrafts.allocated,{html:'first message',chips:[],asFile:[]});
            else assert.equal(app._inputDrafts.allocated, 'first message');
            assert.ok(!app._creatingSidebarChat);
        } else if (scenario === 'first-slow-allocation') {
            // Экран и бабл появляются до ответа /api/chats/new, send_message — после.
            app.allocationGate = deferred();
            const sending = app.sendMessage();
            await tick();
            assert.equal(app.currentChat, 'allocated');
            assert.equal(app.added.length, 1);
            assert.equal(app.added[0][0], 'allocated');
            assert.equal(app.box.field.value, '');
            assert.deepEqual(app.sent, []);
            app.allocationGate.resolve();
            await sending;
            assert.equal(app.sent.length, 1);
            assert.deepEqual(app.order, ['new', 'send']);
            assert.equal(app.chats.find(c => c.id === 'allocated').mini_agent_name, 'Aeon');
        } else {
            await app.sendMessage();
            assert.equal(app.sent.length, 1);
            assert.equal(app.sent[0].chat_id, 'allocated');
            assert.equal(app.sent[0].message, 'first message');
            assert.equal(app.taskChat, 'allocated');
            assert.equal(app._activeRequestId, 'request-A');
            assert.equal(app._sendingInFlightChat, null);
            assert.ok(!app._creatingSidebarChat);
            assert.deepEqual(app.order, ['new', 'send']);
            assert.equal(app.box.inert, false);
            assert.equal(app.box.field.value, '');
            assert.equal(app.added[0][0], 'allocated');
        }
    } else if (scenario.startsWith('response-')) {
        const app = makeApp('A');
        if(scenario.includes('contenteditable')) app.box.field={tagName:'DIV',innerHTML:'original A'};
        else app.box.field.value = 'original A';
        const gate = deferred();
        if (scenario === 'response-json') app.jsonGate = gate; else app.responseGate = gate;
        const sending = app.sendMessage();
        await tick();
        assert.equal(app.sent[0].chat_id, 'A');
        await navigate(app, 'B');
        app._activeRequestId = 'B-request';
        app.box.field.value = 'B typing';
        const modes = [...app.modes], field = app.box.field;
        gate.resolve();
        await sending;
        unchangedComposer(app, field, 'B typing', modes);
        assert.equal(app._activeRequestId, 'B-request');
        assert.deepEqual(app.polling, []);
    } else if (scenario === 'same-chat-noop') {
        const app = makeApp();
        app._inputDrafts.A = 'draft-A';
        const first = app.openChat('A');
        const token = app._miniNavigationVersion;
        await app.openChat('A');
        assert.equal(app._miniNavigationVersion, token, 'no-op must not cancel pending open');
        app.history[0].resolve();
        await first;
        assert.deepEqual(app.restored, ['A']);
    } else throw new Error(scenario);
    console.log(scenario + ' PASS');
}
run(__SCENARIO__).catch(err => {console.error(err); process.exit(1);});
"""


@pytest.mark.parametrize('filename', ['app.js', 'app_sigma.js'])
@pytest.mark.parametrize('scenario', [
    'history-old-first', 'history-new-first', 'history-target-old-first',
    'history-aba', 'same-chat-noop', 'status-aba',
    'send-ws', 'send-ws-aba', 'first-success', 'first-slow-allocation', 'first-open-canceled',
    'response-fetch', 'response-json', 'send-contenteditable', 'first-open-canceled-contenteditable',
])
def test_navigation_methods(filename, scenario):
    run_node(filename, scenario)


@pytest.mark.parametrize('scenario', ['send-upload', 'send-upload-aba'])
def test_main_upload_navigation(scenario):
    run_node('app.js', scenario)


def run_node(filename, scenario):
    assert shutil.which('node'), 'Node is required for executed navigation regressions'
    source = (JS / filename).read_text()
    methods = {
        'open': method(source, 'async openChat(chatId, opts = {})'),
        'send': method(source, 'async sendMessage(customText = null, pollAnswer = null)'),
        'status': method(source, 'async _restoreRunningUI(chatId, savedState = null)'),
        'allocate': method(source, "async _allocateSidebarChat(preview = 'Новый чат', proposal = null)"),
        'key': method(source, '_inputDraftKey(chatId)'),
        'clear': method(source, '_clearInputDraft(chatId)'),
        'save': 'window.InputDrafts?.save(this, chatId);',
        'restore': 'window.InputDrafts?.restore(this, chatId);',
    }
    script = (HARNESS.replace('__METHODS__', json.dumps(methods))
              .replace('__SKELETON__', json.dumps((JS / 'skeleton.js').read_text()))
              .replace('__DRAFTS__', json.dumps((JS / 'input-drafts.js').read_text()))
              .replace('__SCENARIO__', json.dumps(scenario)))
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f'{scenario} PASS' in result.stdout
