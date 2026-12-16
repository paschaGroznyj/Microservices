import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet, InvalidToken

import secrets_runtime as sr

OLD = Fernet.generate_key().decode()
NEW = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os
    for name in list(os.environ):
        if name.startswith('INFISICAL_') or name in ('USER_SECRETS_BACKEND', 'USER_SECRETS_KEYS', 'FERNET_KEY'):
            monkeypatch.delenv(name)
    monkeypatch.setattr(sr.time, 'sleep', lambda _: None)


def configure(monkeypatch):
    for key, value in {'USER_SECRETS_BACKEND': 'infisical',
                       'INFISICAL_URL': 'https://vault.example',
                       'INFISICAL_PROJECT_ID': 'project', 'INFISICAL_ENV': 'prod',
                       'INFISICAL_CLIENT_ID': 'identity',
                       'INFISICAL_CLIENT_SECRET': 'credential-canary'}.items():
        monkeypatch.setenv(key, value)


def transport(monkeypatch, handler):
    real = httpx.Client
    def factory(**kwargs):
        assert kwargs['trust_env'] is False
        assert kwargs['follow_redirects'] is False
        assert kwargs['verify'] is True
        return real(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(sr.httpx, 'Client', factory)


def good_handler(request):
    if request.method == 'POST':
        assert request.url.path == '/api/v1/auth/universal-auth/login'
        assert json.loads(request.content) == {'clientId': 'identity', 'clientSecret': 'credential-canary'}
        return httpx.Response(200, json={'accessToken': 'token-canary'})
    assert request.url.path == '/api/v4/secrets/USER_SECRETS_KEYS'
    assert request.headers['Authorization'] == 'Bearer token-canary'
    assert dict(request.url.params) == {'projectId': 'project', 'environment': 'prod',
                                       'secretPath': '/augent', 'type': 'shared',
                                       'expandSecretReferences': 'false'}
    return httpx.Response(200, json={'secret': {'secretValue': NEW + ',' + OLD}})


def test_env_precedence_rotation(monkeypatch):
    monkeypatch.setenv('FERNET_KEY', OLD)
    monkeypatch.setenv('USER_SECRETS_KEYS', NEW + ',' + OLD)
    f = sr.load_keyring()
    assert f.decrypt(Fernet(OLD).encrypt(b'old')) == b'old'
    assert Fernet(NEW).decrypt(f.encrypt(b'new')) == b'new'
    with pytest.raises(InvalidToken):
        Fernet(OLD).decrypt(f.encrypt(b'new'))


def test_env_missing():
    assert sr.load_keyring(allow_missing=True) is None
    with pytest.raises(sr.KeyringError):
        sr.load_keyring()


@pytest.mark.parametrize('value', ['', 'invalid', ',,'])
def test_invalid_keyring(monkeypatch, value):
    monkeypatch.setenv('USER_SECRETS_KEYS', value)
    with pytest.raises(sr.KeyringError):
        sr.load_keyring()


def test_infisical_protocol_no_env_mutation(monkeypatch, caplog):
    import os
    configure(monkeypatch)
    transport(monkeypatch, good_handler)
    before = dict(os.environ)
    f = sr.load_keyring()
    assert f.decrypt(Fernet(OLD).encrypt(b'old')) == b'old'
    assert Fernet(NEW).decrypt(f.encrypt(b'new')) == b'new'
    assert dict(os.environ) == before
    for canary in (NEW, OLD, 'credential-canary', 'token-canary'):
        assert canary not in caplog.text


@pytest.mark.parametrize('status', [301, 302, 400, 401, 403, 404, 429, 500, 503])
def test_errors_no_fallback_no_leak(monkeypatch, status):
    configure(monkeypatch)
    monkeypatch.setenv('USER_SECRETS_KEYS', OLD)
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(status, text=NEW + ' credential-canary token-canary')
    transport(monkeypatch, handler)
    with pytest.raises(sr.KeyringError) as err:
        sr.load_keyring(allow_missing=True)
    assert len(calls) == (3 if status in (429, 500, 503) else 1)
    assert str(status) in str(err.value)
    assert all(x not in str(err.value) for x in (NEW, 'credential-canary', 'token-canary'))


def test_retries_then_success(monkeypatch):
    configure(monkeypatch)
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(503) if len(calls) < 3 else good_handler(req)
    transport(monkeypatch, handler)
    assert sr.load_keyring().decrypt(Fernet(OLD).encrypt(b'old')) == b'old'
    assert len(calls) == 4


def test_timeout_sanitized(monkeypatch):
    configure(monkeypatch)
    def handler(req):
        raise httpx.ReadTimeout('credential-canary', request=req)
    transport(monkeypatch, handler)
    with pytest.raises(sr.KeyringError, match='transport failure') as err:
        sr.load_keyring()
    assert 'credential-canary' not in str(err.value)


@pytest.mark.parametrize('payload', [{}, [], {'accessToken': 42}, {'accessToken': ''}])
def test_malformed_login(monkeypatch, payload):
    configure(monkeypatch)
    transport(monkeypatch, lambda req: httpx.Response(200, json=payload))
    with pytest.raises(sr.KeyringError):
        sr.load_keyring()


@pytest.mark.parametrize('payload', [{}, {'secret': None}, {'secret': {}},
                                     {'secret': {'secretValue': 5}},
                                     {'secret': {'secretValue': 'bad-key-canary'}}])
def test_malformed_secret(monkeypatch, payload):
    configure(monkeypatch)
    transport(monkeypatch, lambda req: good_handler(req) if req.method == 'POST' else httpx.Response(200, json=payload))
    with pytest.raises(sr.KeyringError) as err:
        sr.load_keyring()
    assert 'bad-key-canary' not in str(err.value)


@pytest.mark.parametrize('url', ['http://vault.example', 'https://user:pass@vault.example',
                               'https://vault.example?x=y', 'https://vault.example/api',
                               'https://vault.example/#frag'])
def test_https_origin_required(monkeypatch, url):
    configure(monkeypatch)
    monkeypatch.setenv('INFISICAL_URL', url)
    with pytest.raises(sr.KeyringError):
        sr.load_keyring()


@pytest.mark.parametrize('name', ['INFISICAL_URL', 'INFISICAL_PROJECT_ID', 'INFISICAL_ENV',
                                'INFISICAL_CLIENT_ID', 'INFISICAL_CLIENT_SECRET'])
def test_missing_config_no_fallback(monkeypatch, name):
    configure(monkeypatch)
    monkeypatch.delenv(name)
    monkeypatch.setenv('FERNET_KEY', OLD)
    with pytest.raises(sr.KeyringError):
        sr.load_keyring()


def test_secret_file(monkeypatch, tmp_path):
    configure(monkeypatch)
    monkeypatch.delenv('INFISICAL_CLIENT_SECRET')
    path = tmp_path / 'bootstrap'
    path.write_text('credential-canary\n')
    monkeypatch.setenv('INFISICAL_CLIENT_SECRET_FILE', str(path))
    transport(monkeypatch, good_handler)
    assert sr.load_keyring() is not None
    # Loader neither creates a cache nor removes an externally managed credential.
    assert list(tmp_path.iterdir()) == [path]


def test_conflicting_bootstrap_sources(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv('INFISICAL_CLIENT_SECRET_FILE', '/missing')
    with pytest.raises(sr.KeyringError, match='only one'):
        sr.load_keyring()


def test_missing_file_sanitized(monkeypatch):
    configure(monkeypatch)
    monkeypatch.delenv('INFISICAL_CLIENT_SECRET')
    monkeypatch.setenv('INFISICAL_CLIENT_SECRET_FILE', '/credential-canary')
    with pytest.raises(sr.KeyringError) as err:
        sr.load_keyring()
    assert 'credential-canary' not in str(err.value)


def test_url_enables_infisical_and_env_conflict(monkeypatch):
    configure(monkeypatch)
    monkeypatch.delenv('USER_SECRETS_BACKEND')
    assert sr.uses_infisical()
    monkeypatch.setenv('USER_SECRETS_BACKEND', 'env')
    with pytest.raises(sr.KeyringError):
        sr.uses_infisical()


def module_from_file(name, filename):
    if filename.startswith('agent_service/'):
        name = 'agent.core.' + name
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_auth_agent_roundtrip_cache_and_startup(monkeypatch):
    configure(monkeypatch)
    calls = []
    def handler(req):
        calls.append(req)
        return good_handler(req)
    transport(monkeypatch, handler)
    auth = module_from_file('auth_test_secrets', 'auth_service/user_secrets.py')
    agent = module_from_file('agent_test_secrets', 'agent_service/app/agent/core/user_secrets.py')
    asyncio.run(auth.initialize_keyring())
    asyncio.run(agent.initialize_keyring())
    assert len(calls) == 4
    token = auth._f().encrypt(json.dumps({'v': 1, 'u': 7, 'p': 'cloudru', 'n': 'default', 's': 'personal-key'}).encode()).decode()
    assert agent.decrypt(7, 'cloudru', 'default', token) == 'personal-key'
    assert agent.decrypt(8, 'cloudru', 'default', token) is None
    assert auth._f() is auth._f()
    assert len(calls) == 4  # network only at startup
    # Once loaded, an Infisical outage cannot break the in-memory keyring.
    transport(monkeypatch, lambda req: httpx.Response(503))
    assert agent.decrypt(7, 'cloudru', 'default', token) == 'personal-key'


@pytest.mark.parametrize('filename', ['auth_service/user_secrets.py', 'agent_service/app/agent/core/user_secrets.py'])
def test_both_initializers_fail_closed(monkeypatch, filename):
    configure(monkeypatch)
    monkeypatch.setenv('FERNET_KEY', OLD)
    transport(monkeypatch, lambda req: httpx.Response(403))
    module = module_from_file('failed_secrets', filename)
    with pytest.raises(sr.KeyringError):
        asyncio.run(module.initialize_keyring())
    assert module._fernet is None


def test_lifespans_load_before_database():
    # Verify integration order without booting DB, Kafka or LLM infrastructure.
    for name in ('auth_service/app.py', 'agent_service/app/main.py'):
        source = (Path(__file__).parents[1] / name).read_text()
        lifespan = source[source.index('async def lifespan'):]
        assert lifespan.index('initialize_keyring()') < lifespan.index('db.init_db_pool()')


@pytest.mark.parametrize('timeout', ['0', '-1', 'nan', 'inf', 'bad', '61'])
def test_invalid_timeout(monkeypatch, timeout):
    configure(monkeypatch)
    monkeypatch.setenv('INFISICAL_TIMEOUT_SECONDS', timeout)
    with pytest.raises(sr.KeyringError, match='TIMEOUT'):
        sr.load_keyring()


def test_invalid_json(monkeypatch):
    configure(monkeypatch)
    transport(monkeypatch, lambda req: httpx.Response(200, content=b'not-json-key-canary'))
    with pytest.raises(sr.KeyringError, match='JSON') as err:
        sr.load_keyring()
    assert 'canary' not in str(err.value)


@pytest.mark.parametrize('path,name', [('relative', 'KEY'), ('/', ''), ('/', 'a/b')])
def test_invalid_secret_location(monkeypatch, path, name):
    configure(monkeypatch)
    monkeypatch.setenv('INFISICAL_SECRET_PATH', path)
    monkeypatch.setenv('INFISICAL_SECRET_NAME', name)
    with pytest.raises(sr.KeyringError, match='path/name'):
        sr.load_keyring()


@pytest.mark.parametrize('filename', ['auth_service/app.py', 'agent_service/app/main.py'])
def test_real_lifespan_aborts_before_db(monkeypatch, filename):
    # Execute the actual lifespan function AST, not the heavyweight module imports.
    import ast
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    configure(monkeypatch)
    transport(monkeypatch, lambda req: httpx.Response(403))
    auth = module_from_file('lifespan_auth', 'auth_service/user_secrets.py')
    agent = module_from_file('lifespan_agent', 'agent_service/app/agent/core/user_secrets.py')
    monkeypatch.setitem(__import__('sys').modules, 'agent.core.user_secrets', agent)
    tree = ast.parse((Path(__file__).parents[1] / filename).read_text())
    fn = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == 'lifespan')
    db = SimpleNamespace(init_db_pool=AsyncMock())
    namespace = {'asynccontextmanager': asynccontextmanager, 'FastAPI': object,
                 'user_secrets': auth, 'db': db}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), filename, 'exec'), namespace)
    async def start():
        async with namespace['lifespan'](object()):
            pytest.fail('must not become ready')
    with pytest.raises(sr.KeyringError):
        asyncio.run(start())
    db.init_db_pool.assert_not_awaited()


def test_production_auth_does_not_reload():
    dockerfile = (Path(__file__).parents[1] / 'auth_service/Dockerfile').read_text()
    cmd = next(line for line in dockerfile.splitlines() if line.startswith('CMD'))
    assert '--reload' not in cmd  # startup error must exit PID1 for restart policy
