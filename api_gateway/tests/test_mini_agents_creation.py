"""Exercise the exact main/Sigma allocation and first-send methods under delayed network.
Only unrelated navigation, stream setup, file widgets, and fetch are replaced by test doubles.
"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('filename', ['app.js', 'app_sigma.js'])
def test_first_message_opens_chat_before_allocation_resolves(filename):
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
const LOCAL={mini_agent_type:'teal',mini_agent_name:'ExaXii'};
const boundary=new Error('stream boundary');
const report=console.error;const errors=[];console.error=(...args)=>errors.push(args);
global.window={FileAttach:{getFilesMeta:()=>[],moveTo:(ctx)=>calls.push(['move',ctx])},
 ChatMiniAgents:{randomIdentity:()=>({...LOCAL})}};
let calls=[],clear=0,opened=[],saved=0,requests=[];
function makeApp(){
 calls=[];clear=0;opened=[];saved=0;requests=[];errors.length=0;
 const field={tagName:'TEXTAREA',value:'First message'};
 const box={inert:false,querySelector:s=>s==='#message-input'?field:null};
 return {
  field,box,chats:[],currentChat:null,_runState:'idle',_miniNavigationVersion:0,
  _allocateSidebarChat:new AsyncFunction('preview = \'Новый чат\'','proposal = null',__ALLOC_BODY__),
  createNewChat:new AsyncFunction(__CREATE_BODY__),sendMessage:new AsyncFunction('customText = null','pollAnswer = null',__SEND_BODY__),
  getInputContainer:()=>box,getInputText:()=>field.value,hasAttachedFiles:()=>false,
  _collectPastedFiles:()=>[],isAgentAvailable:()=>true,generateChatId:()=>'local-42',
  renderChats(){calls.push(['render']);},
  clearInput(f){clear++;f.value='';},_clearInputDraft(){saved++;},
  _inputDraftKey:id=>id||'__start__',
  async openChat(id,opts){opened.push([id,opts]);this.currentChat=id;this._miniNavigationVersion++;},
  _hardResetStreamState(id){assert.equal(id,'local-42');throw boundary;},
  showToast(msg){calls.push(['toast',msg]);},
 };
}
function deferred(){let done;return {promise:new Promise(r=>done=r),resolve:v=>done(v)};}
const settle=()=>new Promise(r=>setImmediate(r));
const renders=()=>calls.filter(c=>c[0]==='render').length;
function serve(reply){global.fetch=async(url,opts)=>{assert.equal(url,'/api/chats/new');requests.push(JSON.parse(opts.body));return reply();};}
(async()=>{
 // Кнопка «Новый чат»: id и личность выдаёт сервер, как и раньше.
 let app=makeApp();serve(()=>({ok:true,json:async()=>({chat_id:'persisted-42',mini_agent_type:'blue',mini_agent_name:'VegaLux'})}));
 const created=await app.createNewChat();assert.equal(created,'persisted-42');assert.deepEqual(requests,[{}]);
 assert.equal(app.chats[0].mini_agent_type,'blue');assert.equal(app.chats[0].mini_agent_name,'VegaLux');
 assert.equal(opened[0][0],created);assert.equal(app._creatingSidebarChat,false);
 // Первое сообщение: чат открывается до ответа сервера, с локальной личностью.
 app=makeApp();let pending=deferred();
 serve(async()=>{await pending.promise;return {ok:true,json:async()=>({chat_id:'local-42',...LOCAL})};});
 await assert.rejects(app.sendMessage(),e=>e===boundary);
 assert.deepEqual(opened,[['local-42',{isNewChat:true}]]);
 assert.deepEqual(requests,[{chat_id:'local-42',...LOCAL}]);
 assert.equal(app.chats.length,1);assert.equal(app.chats[0].mini_agent_type,'teal');assert.equal(app.chats[0].mini_agent_name,'ExaXii');
 assert.equal(clear,1);assert.equal(saved,1);assert.equal(app.box.inert,false);
 const before=renders();pending.resolve();await settle();
 assert.equal(renders(),before,'confirmed identity must not re-render the row');
 assert.equal(app._miniMutationVersion,1);assert.equal(errors.length,0);
 // Ретрай вернул ранее сохранённую личность — строка перерисовывается с ней.
 app=makeApp();serve(()=>({ok:true,json:async()=>({chat_id:'local-42',mini_agent_type:'pink',mini_agent_name:'NyxZen'})}));
 await assert.rejects(app.sendMessage(),e=>e===boundary);await settle();
 assert.equal(app.chats.length,1);assert.equal(app.chats[0].mini_agent_type,'pink');assert.equal(app.chats[0].mini_agent_name,'NyxZen');
 assert.equal(calls.at(-1)[0],'render');
 // Ошибка сервера не возвращает на стартовый экран и не теряет сообщение.
 app=makeApp();serve(()=>({ok:false,status:503}));
 await assert.rejects(app.sendMessage(),e=>e===boundary);await settle();
 assert.equal(app.currentChat,'local-42');assert.equal(clear,1);assert.equal(app.chats[0].mini_agent_name,'ExaXii');
 assert.equal(errors.length,1);assert.match(String(errors[0][0]),/New chat allocation failed/);
 // Ответ с чужим chat_id отвергается и не попадает в сайдбар.
 app=makeApp();serve(()=>({ok:true,json:async()=>({chat_id:'other',...LOCAL})}));
 await assert.rejects(app._allocateSidebarChat('x',{chat_id:'local-42',...LOCAL}),/другой chat_id/);
 assert.equal(app.chats.length,0);
 // Кнопка «Новый чат» учитывает навигацию и не создаёт дубли.
 app=makeApp();pending=deferred();
 serve(async()=>{await pending.promise;return {ok:true,json:async()=>({chat_id:'persisted-42',...LOCAL})};});
 const direct=app.createNewChat();assert.equal(await app.createNewChat(),null);app._miniNavigationVersion++;pending.resolve();await direct;
 assert.equal(requests.length,1);assert.equal(opened.length,0);
 console.log('optimistic first-message + server identity + failure + create guards PASS');
})().catch(e=>{report(e);process.exit(1);});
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


def test_client_identity_generator_matches_sql_defaults():
    import re
    root = Path(__file__).parents[2]
    sql = (root / 'postgres/sql/02_chats/09_chat_mini_agents.sql').read_text()
    js = (root / 'api_gateway/static/js/chat-mini-agents.js').read_text()
    sql_arrays = [re.findall(r"'([^']+)'", a) for a in re.findall(r"ARRAY\[([^\]]+)\]", sql)]
    types, heads, tails = sql_arrays[:3]
    assert re.findall(r"NAME_HEADS = Object.freeze\(\[([^\]]+)\]", js)[0].replace("'", '').replace(' ', '').split(',') == heads
    assert re.findall(r"NAME_TAILS = Object.freeze\(\[([^\]]+)\]", js)[0].replace("'", '').replace(' ', '').split(',') == tails
    assert re.findall(r"\[\'(\w+)\', \'\w+\', \'#", js) == types
