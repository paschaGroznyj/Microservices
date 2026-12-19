"""Exercise the exact main/Sigma allocation and first-send methods under delayed network.
Only unrelated navigation, stream setup, file widgets, and fetch are replaced by test doubles.
"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('filename', ['app.js', 'app_sigma.js'])
def test_first_message_canonical_identity_and_allocation_races(filename):
    if not shutil.which('node'):
        pytest.skip('node required')
    source = (Path(__file__).parents[1] / 'static/js' / filename).read_text()
    allocate = source.split('    async _allocateSidebarChat(', 1)[1].split('    async createNewChat()', 1)[0].rsplit('}', 1)[0]
    create = source.split('    async createNewChat() {', 1)[1].split('    startNewChat()', 1)[0].rsplit('}', 1)[0]
    send = source.split('    async sendMessage(customText = null, pollAnswer = null) {', 1)[1].split('    /* ═', 1)[0]
    # sendMessage is followed by different methods between gateways. Stop at the
    # first class-level method closing brace, preserving the actual full body.
    send = send[:send.index('\n    }\n')]
    script = r"""
const assert=require('node:assert/strict');
const AsyncFunction=Object.getPrototypeOf(async function(){}).constructor;
const ALLOCATION={chat_id:'persisted-42',mini_agent_type:'teal',mini_agent_name:'ExaXii'};
const boundary=new Error('stream boundary');
global.window={FileAttach:{getFilesMeta:()=>[],moveTo:(ctx)=>calls.push(['move',ctx])}};
let calls=[],clear=0,opened=[],saved=0;
function makeApp(){
 calls=[];clear=0;opened=[];saved=0;
 const field={tagName:'TEXTAREA',value:'First message'};
 const box={inert:false,querySelector:s=>s==='#message-input'?field:null};
 return {
  field,box,chats:[],currentChat:null,_runState:'idle',_miniNavigationVersion:0,
  _allocateSidebarChat:new AsyncFunction('preview = \'Новый чат\'',__ALLOC_BODY__),
  createNewChat:new AsyncFunction(__CREATE_BODY__),sendMessage:new AsyncFunction('customText = null','pollAnswer = null',__SEND_BODY__),
  getInputContainer:()=>box,getInputText:()=>field.value,hasAttachedFiles:()=>false,
  _collectPastedFiles:()=>[],isAgentAvailable:()=>true,
  renderChats(){calls.push(['render']);},
  clearInput(f){clear++;f.value='';},_clearInputDraft(){saved++;},
  _inputDraftKey:id=>id||'__start__',
  async openChat(id,opts){opened.push([id,opts]);this.currentChat=id;this._miniNavigationVersion++;},
  _hardResetStreamState(id){assert.equal(id,ALLOCATION.chat_id);throw boundary;},
  showToast(msg){calls.push(['toast',msg]);},
 };
}
function deferred(){let done;return {promise:new Promise(r=>done=r),resolve:v=>done(v)};}
(async()=>{
 let app=makeApp();global.fetch=async()=>({ok:true,json:async()=>ALLOCATION});
 const created=await app.createNewChat();assert.equal(created,ALLOCATION.chat_id);
 assert.equal(app.chats[0].mini_agent_type,'teal');assert.equal(app.chats[0].mini_agent_name,'ExaXii');
 assert.equal(opened[0][0],created);assert.equal(app._creatingSidebarChat,false);
 app=makeApp();await assert.rejects(app.sendMessage(),e=>e===boundary);
 assert.equal(app.chats[0].mini_agent_type,'teal');assert.equal(app.chats[0].mini_agent_name,'ExaXii');
 assert.equal(opened[0][1].isNewChat,true);assert.equal(clear,1);assert.equal(saved,1);assert.equal(app.box.inert,false);
 // No duplicate allocation or send before the first allocation resolves.
 app=makeApp();let pending=deferred(),requests=0;
 global.fetch=async()=>{requests++;await pending.promise;return {ok:true,json:async()=>ALLOCATION};};
 const sending=app.sendMessage();assert.equal(app.box.inert,true);
 await app.sendMessage();assert.equal(requests,1);pending.resolve();await assert.rejects(sending,e=>e===boundary);assert.equal(app.box.inert,false);
 // Navigation is newer user intent: late response must not reopen the new chat.
 app=makeApp();pending=deferred();const navigating=app.sendMessage();
 app.currentChat='other-chat';app._miniNavigationVersion++;pending.resolve();await navigating;
 assert.equal(app.currentChat,'other-chat');assert.equal(opened.length,0);assert.equal(clear,0);assert.equal(saved,0);assert.equal(app.box.inert,false);
 // Programmatic draft changes during inert allocation must not be erased either.
 app=makeApp();pending=deferred();const editing=app.sendMessage();app.field.value='Changed draft';pending.resolve();await editing;
 assert.equal(app.field.value,'Changed draft');assert.equal(opened.length,0);assert.equal(clear,0);assert.equal(app.box.inert,false);
 // Server failure preserves the draft/files and always releases the creation guard.
 app=makeApp();global.fetch=async()=>({ok:false,status:503});await app.sendMessage();
 assert.equal(app.field.value,'First message');assert.equal(clear,0);assert.equal(opened.length,0);assert.equal(app.box.inert,false);assert.equal(app._creatingSidebarChat,false);
 // Direct create also respects navigation and avoids duplicates.
 app=makeApp();pending=deferred();requests=0;
 global.fetch=async()=>{requests++;await pending.promise;return {ok:true,json:async()=>ALLOCATION};};
 const direct=app.createNewChat();assert.equal(await app.createNewChat(),null);app._miniNavigationVersion++;pending.resolve();await direct;
 assert.equal(requests,1);assert.equal(opened.length,0);
 console.log('canonical identity + first-message + duplicate + draft + navigation + failure guards PASS');
})().catch(e=>{console.error(e);process.exit(1);});
""".replace('__ALLOC_BODY__', json.dumps(allocate.split('{', 1)[1])).replace('__CREATE_BODY__', json.dumps(create)).replace('__SEND_BODY__', json.dumps(send))
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('filename', ['app.js', 'app_sigma.js'])
def test_fork_renders_server_inherited_identity(filename):
    if not shutil.which('node'):
        pytest.skip('node required')
    source = (Path(__file__).parents[1] / 'static/js' / filename).read_text()
    body = source.split('    async _forkChatFrom(point, btn) {', 1)[1].split('\n    }\n', 1)[0]
    script = r"""
const assert=require('node:assert/strict');
const AsyncFunction=Object.getPrototypeOf(async function(){}).constructor;
const child={chat_id:'child',mini_agent_type:'purple',mini_agent_name:'ForkAeon',auto_title:'Ветка'};
global.fetch=async()=>({ok:true,json:async()=>child});
const app={currentChat:'parent',chats:[{id:'parent',mini_agent_type:'mint',mini_agent_name:'ParentXii'}],
 renderChats(){const chat=this.chats.find(c=>c.id==='child');assert.equal(chat.mini_agent_name,'ForkAeon');assert.equal(chat.mini_agent_type,'purple');},
 showToast(){},async openChat(id){this.currentChat=id;},fork:new AsyncFunction('point','btn',__FORK_BODY__)};
(async()=>{await app.fork('message',null);assert.equal(app.currentChat,'child');assert.equal(app.chats.find(c=>c.id==='parent').mini_agent_name,'ParentXii');assert.equal(app._miniMutationVersion,1);})();
""".replace('__FORK_BODY__', json.dumps(body))
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('filename', ['app.js', 'app_sigma.js'])
def test_auth_reload_resolves_chat_identity_instead_of_fabricating_a_placeholder(filename):
    source = (Path(__file__).parents[1] / 'static/js' / filename).read_text()
    method = source.split('    async _restoreSessionAfterAuthReload(', 1)[1].split('\n    }\n', 1)[0]
    assert 'await this._ensureChatInList(cid)' in method
    assert 'this.chats.unshift' not in method
    assert 'mini_agent_name' in source.split('    async _forkChatFrom(', 1)[1].split('\n    }\n', 1)[0]
