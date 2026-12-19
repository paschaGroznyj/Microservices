"""Both gateways delegate to the inline editor; browser tests cover DB persistence and visible-title prefilling."""
import json
import shutil
import subprocess
from pathlib import Path
import pytest

@pytest.mark.parametrize('filename',['app.js','app_sigma.js'])
def test_rename_uses_inline_sidebar_editor_not_a_modal(filename):
    if not shutil.which('node'):pytest.skip('node required')
    source=(Path(__file__).parents[1]/'static/js'/filename).read_text()
    method=source.split('    _renameChat(chatId) {',1)[1].split('    async _favoriteChat(',1)[0].rsplit('}',1)[0]
    script='''
const assert=require('node:assert/strict');let actual;
global.window={ChatMiniAgents:{edit(...args){actual=args;return 'inline';}}};
const app={rename: new Function('chatId',BODY)};
assert.equal(app.rename('owned-chat'),'inline');
assert.deepEqual(actual,[app,'owned-chat','chat']);
'''.replace('BODY',json.dumps(method))
    subprocess.run(['node','-e',script],check=True,capture_output=True,text=True)
    assert '_askChatRename' not in source
    assert 'sidebar-rename-overlay' not in source
