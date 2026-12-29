"""Run with FreeHand v0.2.1 tests/fixtures. Real stdio and local offline provider."""
import json
import os
from pathlib import Path
import pytest
from test_acp import (peers, configure, updates, FakeResponses, call, say,
                      test_cancel_running_command_and_continue,
                      test_two_prompts_run_concurrently_with_distinct_cwds_and_mcp)

@pytest.fixture(autouse=True)
def launch(monkeypatch):
    import subprocess
    popen = subprocess.Popen
    def start(cmd, *a, **kw):
        if isinstance(cmd,list) and cmd[1:] == ['-m','freehand','acp']:
            cmd = [cmd[0], os.environ.get('TEST_ADAPTER', str(Path(__file__).with_name('adapter.py')))]
        return popen(cmd,*a,**kw)
    monkeypatch.setattr(subprocess, 'Popen', start)

def test_steer_with_tool_and_recover(peers,tmp_path):
    srv=FakeResponses([[call('bash',1,command='sleep 1; printf ready')],[say('redirected')],[say('after')]])
    configure(srv)
    try:
        p=peers(); init=p.initialize()
        assert init['_meta']['steering']['supported'] is True
        assert init['agentCapabilities']['_meta']['openbot.concurrentTurns'] is True
        sid=p.new(tmp_path)
        req={'sessionId':sid,'prompt':[{'type':'text','text':'secondary-signal-287'}]}
        assert p.request('_session/steering',req)['outcome']=='promptRequired'
        first=p.prompt(sid,'initial')
        p.until(lambda m: m.get('params',{}).get('update',{}).get('sessionUpdate')=='tool_call')
        assert p.request('_session/steering',req)['outcome']=='injected'
        result=p.response(first)['result']
        assert result['stopReason']=='end_turn'
        assert len(srv.requests)==2 and json.dumps(srv.requests[1]).count('secondary-signal-287')==1
        assert updates(p,'tool_call_update')[-1]['status']=='completed'
        assert result['usage']['totalTokens']>0
        p.close(); p=peers(); p.initialize()
        p.request('session/load',{'sessionId':sid,'cwd':str(tmp_path),'mcpServers':[]})
        assert p.response(p.prompt(sid,'after'))['result']['stopReason']=='end_turn'
        assert len(srv.requests)==3
    finally:
        srv.close()
