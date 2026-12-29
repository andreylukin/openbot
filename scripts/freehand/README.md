# FreeHand 0.2.1 ACP bridge

The preset discovers the stock CLI. To enable steering, add a custom ACP command instead: use the absolute path to the Python interpreter with `freehand==0.2.1` installed and arguments `-IB /absolute/path/to/adapter.py`. Keep the existing account, working directory and MCP environment. Switch back to `freehand acp` for rollback. The bridge uses version-specific controller internals; it refuses other versions.

Text steering uses `_session/steering`; receipt means the controller consumed the message, not that the model followed it. Idle/late requests require a normal prompt. Stop uses native `session/cancel`. Completed prompts include token deltas when available. No new model selection, approval or permission policy is installed.

Only a server built with the accompanying scheduler changes recognizes `agentCapabilities._meta["openbot.concurrentTurns"] === true`. Separate threads can overlap subject to configured task limits; one thread still processes one prompt at a time. Other adapters remain serial unless explicitly opted in.

## Offline verification

From the OpenBot root, use a Python environment with FreeHand 0.2.1, pytest and FreeHand's test dependencies installed. Set FH to an absolute path to a clean Microsoft FreeHand v0.2.1 checkout. The integration suite imports its test fixtures and uses a local responses server, not an account.

```sh
python -IB scripts/freehand/test_adapter.py
PYTHONPATH="$FH/tests:$FH/src" python -m pytest -q scripts/freehand/test_openbot_runtime.py
bun scripts/custom-acp-agent-e2e.ts
bun scripts/custom-acp-concurrency-e2e.ts
```
