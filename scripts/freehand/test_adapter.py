import json
from pathlib import Path
import runpy
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from freehand import acp, control

ENTRY = Path(__file__).with_name("adapter.py")
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}


class TestWire(unittest.TestCase):
    def test_initialize(self):
        self.assertTrue(ENTRY.is_file())
        p = subprocess.run([sys.executable, "-IB", str(ENTRY)], input=json.dumps(INIT) + "\n",
                           capture_output=True, text=True, timeout=10, env={"HOME": "/nonexistent"})
        self.assertEqual(p.returncode, 0, p.stderr)
        result = json.loads(p.stdout)["result"]
        self.assertEqual(result["agentInfo"]["version"], "0.2.1")
        self.assertIs(result["_meta"]["steering"]["supported"], True)
        self.assertTrue(result["agentCapabilities"]["loadSession"])


TEXT = [{"type": "text", "text": "use the other branch"}]
PROBE = [{"type": "image", "mimeType": "image/png", "data": ""}]
IDLE = {"outcome": "promptRequired", "reason": "noRunningTurn"}


class TestSteering(unittest.TestCase):
    def setUp(self):
        self.out = []
        self.server = runpy.run_path(str(ENTRY))["Server"](self.out.append)
        self.server.receive(json.dumps(INIT).encode())
        ctl = self.ctl = control.Controller.__new__(control.Controller)
        ctl.lock = threading.RLock()
        ctl.listeners, ctl.waiting, ctl.queued, ctl.deferred = [], [], [], []
        ctl.busy, ctl.stopping, ctl.closed = True, False, False
        ctl.state = lambda: {}
        ctl.emit = lambda event: [listener(event) for listener in ctl.listeners]
        agent = ctl.agent = control.Agent.__new__(control.Agent)
        agent._inbox_lock, agent._inbox, agent._steer = threading.Lock(), [], None
        self.conv = acp.Conversation(ctl, Mock(), self.out.append)
        self.conv.active = True
        self.server.sessions["s"] = self.conv
        with patch.object(acp.Server, "open", return_value={"sessionId": "s"}):
            self.server.open({}, load=False)
        self.out.clear()

    def steer(self, blocks=TEXT, rid=2, sid="s"):
        self.server.receive(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "_session/steering",
                                        "params": {"sessionId": sid, "prompt": blocks}}).encode())

    def test_probe_only_refused_while_running(self):
        self.steer(PROBE)
        self.assertEqual(self.out[-1]["error"]["data"], {"field": "prompt"})
        self.ctl.busy = False
        self.steer(PROBE)
        self.assertEqual(self.out[-1]["result"], IDLE)
        self.assertFalse(self.ctl.waiting)

    def test_real_controller_delivery_once(self):
        live = []
        self.ctl.agent._steer = live.append
        self.steer()
        self.assertEqual(live, ["use the other branch"])
        self.assertFalse(self.out)
        self.assertFalse(self.ctl.deferred)
        self.ctl.agent.journal = Mock()
        self.ctl.agent.observe = lambda kind, **data: self.ctl.observe(kind, data)
        self.ctl.agent.steered(live)
        self.assertEqual(self.out, [{"id": 2, "jsonrpc": "2.0", "result": {"outcome": "injected"}}])
        self.assertFalse(self.ctl.agent.take_pending())
        self.assertFalse(self.server.pending)

    def test_turn_end_withdraws_before_native_followup(self):
        self.steer()
        self.ctl.emit({"type": "turn_end", "status": "replied"})
        self.assertFalse(self.ctl.agent.take_pending(limit=1))
        self.assertFalse(self.ctl.waiting)
        self.steer(rid=3)
        self.assertEqual([m["result"] for m in self.out], [IDLE, IDLE])

    def test_failure_after_enqueue_never_retries_or_starts_followup(self):
        self.ctl.state = Mock(side_effect=RuntimeError("private"))
        self.steer()
        self.ctl.emit({"type": "turn_end", "status": "done"})
        self.assertFalse(self.ctl.agent.take_pending())
        self.assertEqual([m["result"] for m in self.out], [IDLE])

    def test_controller_work_drain_race(self):
        ctl = self.ctl
        ctl.pending = {}
        ctl._finish_work = Mock()
        def turn(text, images):
            self.steer()
            ctl.emit({"type": "turn_end", "status": "replied"})
            self.steer(rid=3)
            return True
        ctl.turn = Mock(side_effect=turn)
        ctl.work("work", [])
        ctl.turn.assert_called_once_with("work", [])
        self.assertEqual([m["result"] for m in self.out], [IDLE, IDLE])

    def test_duplicate_outstanding_id_and_cancel(self):
        self.steer()
        self.steer()
        self.assertEqual(self.out[-1]["error"]["code"], -32600)
        self.assertEqual(len(self.ctl.waiting), 1)
        self.ctl.interrupt = Mock()
        self.server.receive(b'{"jsonrpc":"2.0","method":"session/cancel","params":{"sessionId":"s"}}')
        self.steer(rid=3)
        self.ctl.emit({"type": "turn_end", "status": "interrupted"})
        self.assertEqual([m["result"] for m in self.out[1:]], [IDLE, IDLE])
        self.assertFalse(self.ctl.agent.take_pending())
        self.assertFalse(self.server.pending)

    def test_invalid_and_unknown(self):
        for blocks in ([], None, TEXT + PROBE, [{"type": "text", "text": " "}], [42]):
            self.steer(blocks)
            self.assertEqual(self.out[-1]["error"]["data"], {"field": "prompt"})
        self.steer(sid="missing")
        self.assertEqual(self.out[-1]["error"]["code"], -32602)
        self.assertNotIn("data", self.out[-1]["error"])
        self.assertFalse(self.ctl.waiting)

    def test_cancelled_stopping_or_inactive(self):
        for obj, key, value in [(self.conv, "cancelled", True), (self.ctl, "stopping", True),
                                (self.conv, "active", False), (self.ctl, "busy", False)]:
            with patch.object(obj, key, value):
                self.steer()
                self.assertEqual(self.out[-1]["result"], IDLE)
        self.assertFalse(self.ctl.queued)


if __name__ == "__main__":
    unittest.main()
