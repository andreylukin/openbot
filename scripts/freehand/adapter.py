"""OpenBot steering extension for FreeHand 0.2.1's stdio ACP server."""
from freehand import acp


IDLE = {"outcome": "promptRequired", "reason": "noRunningTurn"}
INVALID = {"error": {"code": -32602, "message": "Steering requires nonempty text.",
                     "data": {"field": "prompt"}}}
DEFERRED = object()


class Steering:
    def __init__(self, conv, finish):
        self.conv, self.finish = conv, finish
        self.ended = False
        self.requests = {}  # native queue id -> (RPC id, text)
        conv.ctl.listeners.append(self.event)

    def event(self, event):
        ctl = self.conv.ctl
        with ctl.lock:
            if event["type"] == "user":
                if not event.get("queued"):
                    self.ended = False
                elif item := self.requests.pop(event.get("queue_id"), None):
                    self.finish(item[0], {"result": {"outcome": "injected"}})
            elif event["type"] in ("turn_end", "idle"):
                self.ended = True
                # Controller.work promotes leftover inbox items to separate turns
                # immediately after turn_end. Withdraw ours before that drain.
                while self.requests:
                    _, (rid, text) = self.requests.popitem()
                    if ctl.agent.withdraw_pending(text) is not None:
                        ctl.forget_waiting(text, "steer", latest=True)
                    self.finish(rid, {"result": IDLE})

    def send(self, blocks, rid):
        conv, ctl = self.conv, self.conv.ctl
        # Controller emits into Conversation under its RLock, never invert it.
        # Holding it through send prevents the idle branch starting a prompt.
        with ctl.lock, conv.lock:
            if (not conv.active or conv.cancelled or self.ended or not ctl.busy
                    or ctl.stopping or ctl.closed):
                return IDLE
            if not isinstance(blocks, list) or not all(
                    isinstance(b, dict) and b.get("type") == "text" for b in blocks):
                return INVALID
            try:
                text, _ = acp.content(blocks)
                text.encode("utf-8")
            except (acp.RpcError, UnicodeError):
                return INVALID
            if "\x00" in text:
                return INVALID
            before = len(ctl.waiting)
            try:
                ctl.send(text, mode="steer")
            except Exception:
                # send builds UI state *after* enqueue. If that failed, the
                # native receipt still owns this request; never send twice.
                if len(ctl.waiting) == before:
                    raise
            self.requests[ctl.waiting[-1]["id"]] = (rid, text.strip())
            return DEFERRED


class Server(acp.Server):
    def open(self, params, *, load):
        result = super().open(params, load=load)
        conv = self.sessions[params["sessionId"] if load else result["sessionId"]]
        conv.steering = Steering(conv, self.finish)
        return result

    def finish(self, rid, reply):
        # Stock receive wraps every extension result and strips RpcError.data.
        result = reply.get("result")
        if result is not DEFERRED:
            super().finish(rid, INVALID if result is INVALID else reply)

    def dispatch(self, method, params, rid):
        if self.initialized and method == "session/prompt":
            conv = self.sessions.get(acp.string(params, "sessionId"))
            if conv is not None:
                before = dict(conv.ctl.agent.meta)

                def complete(request_id, reply):
                    result = reply.get("result", {})
                    if result.get("stopReason") == "end_turn":
                        after = conv.ctl.agent.meta
                        inp, out, cached, written = (
                            after.get(k, 0) - before.get(k, 0)
                            for k in ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens")
                        )
                        if min(inp - cached - written, out, cached, written) >= 0 and inp + out:
                            result["usage"] = {"totalTokens": inp + out, "inputTokens": inp - cached - written,
                                               "outputTokens": out, "cachedReadTokens": cached,
                                               "cachedWriteTokens": written}
                    self.finish(request_id, reply)

                conv.prompt(rid, params.get("prompt"), complete)
                return {}
        if self.initialized and method == "_session/steering":
            conv = self.sessions.get(acp.string(params, "sessionId"))
            if conv is None:
                raise acp.RpcError(-32602, "Unknown sessionId.")
            return conv.steering.send(params.get("prompt"), rid)
        result = super().dispatch(method, params, rid)
        if method == "initialize":
            result.setdefault("_meta", {})["steering"] = {"supported": True}
            result["agentCapabilities"].setdefault("_meta", {})["openbot.concurrentTurns"] = True
        return result


if __name__ == "__main__":
    if acp.__version__ != "0.2.1":
        raise SystemExit("This adapter requires FreeHand 0.2.1")
    acp.Server = Server  # acp.run constructs this directly; process-local only.
    raise SystemExit(acp.run())
