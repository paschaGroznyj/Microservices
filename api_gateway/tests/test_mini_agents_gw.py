import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from gw_shared import mini_agents_gw as gw

@pytest.fixture
def env():
    user={'value':{'user_id':7}}
    upstream=MagicMock()
    upstream.post=AsyncMock(return_value=httpx.Response(200,json={'mini_agent_type':'teal','mini_agent_name':'ExaXii'}))
    gw.bind(get_client=lambda:upstream,get_user=AsyncMock(side_effect=lambda req:user['value']),chats_url='http://chats/')
    app=FastAPI();app.include_router(gw.router)
    return TestClient(app),upstream,user

@pytest.mark.parametrize('body',[{},None,[],{'mini_agent_type':'red'},{'mini_agent_type':None},{'mini_agent_name':'two words'},{'mini_agent_name':'Экс'},{'mini_agent_name':'Exa\n'},{'mini_agent_name':'A'*33},{'mini_agent_name':7},{'mini_agent_name':'Exa','user_id':8},{'mini_agent_name':'Exa','chat_id':'other'}])
def test_invalid_or_spoofed_identity(env,body):
    client,up,_=env
    assert client.post('/api/chats/c1/mini-agent',json=body).status_code==422
    up.post.assert_not_awaited()

@pytest.mark.parametrize('body',[{'mini_agent_type':v} for v in ['mint','purple','pink','blue','green','peach','yellow','teal']]+[{'mini_agent_name':'AetherXii'},{'mini_agent_type':'pink','mini_agent_name':'Exa12'}])
def test_canonical_identity_and_authenticated_owner(env,body):
    client,up,_=env
    r=client.post('/api/chats/c1/mini-agent',json=body)
    assert r.status_code==200 and r.json()['mini_agent_name']=='ExaXii'
    assert r.headers['cache-control']=='no-store'
    assert up.post.await_args.args==('http://chats/chat/mini-agent',)
    assert up.post.await_args.kwargs['json']==dict(chat_id='c1',user_id=7,**body)

@pytest.mark.parametrize('status',[404,422,503])
def test_upstream_status(env,status):
    client,up,_=env;up.post.return_value=httpx.Response(status,json={'detail':'upstream'})
    assert client.post('/api/chats/c1/mini-agent',json={'mini_agent_name':'Exa'}).status_code==status

def test_auth_and_network_error(env):
    client,up,user=env;user['value']=None
    assert client.post('/api/chats/c1/mini-agent',json={'mini_agent_name':'Exa'}).status_code==401
    up.post.assert_not_awaited()
    user['value']={'user_id':7};up.post.side_effect=httpx.ConnectError('down')
    assert client.post('/api/chats/c1/mini-agent',json={'mini_agent_name':'Exa'}).status_code==502

@pytest.mark.parametrize('gateway',['api_gateway/app.py','api_gateway_sigma/app.py'])
def test_both_gateways_register_shared_router(gateway):
    text=(Path(__file__).resolve().parents[2]/gateway).read_text()
    assert 'app.include_router(_mini_agents_gw.router)' in text
    assert 'get_user=get_current_user' in text
