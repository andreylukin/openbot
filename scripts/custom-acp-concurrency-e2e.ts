import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { AGENT_PROVIDERS, agentTaskLimit, decodeAgentTaskLimitSettings } from "@openbot/contracts/ipc";
import { AGENT_TASK_LIMIT_CODECS, AGENT_TASK_LIMIT_ROUTES } from "@openbot/contracts/team-protocol/agent-task-limit-v1";
import { AgentService } from "../src/backend/agent-service";
import { AgentStore } from "../src/backend/agent-store";
import { runCauseEffect } from "../src/backend/effect-boundary";
import { MailboxStore } from "../src/backend/mailbox-store";
import { OpenBotDatabase } from "../src/backend/openbot-database";
import { idleAgentBrowser, installFakeAgent, waitForProvider } from "./provider-fakes/host";

const root = await mkdtemp(join(tmpdir(), "openbot-acp-concurrency-"));
process.env.HOME = root;
const data = join(root, "state");
const database = new OpenBotDatabase(data);
const store = new AgentStore(data, root, database);
const command = join(root, "fake-acp");
await installFakeAgent(command, "custom-acp");
const configs = ["parallel", "serial", "malformed", "fallback"].map((id) => ({
  id,
  name: id,
  command,
  args: [],
  usagePrompt: null,
  env: [
    ...(id === "parallel" ? [{ name: "FAKE_PAIR_PROMPTS", value: "1" }] : []),
    { name: "FAKE_LOG", value: join(root, `${id}.jsonl`) },
    ...(id === "fallback" ? [] : [{ name: "FAKE_MODELS", value: "1" }]),
    ...(id === "serial" ? [] : [{ name: "FAKE_CONCURRENT", value: id === "malformed" ? "true" : "yes" }]),
  ],
}));
const agents = new AgentService({
  store,
  mailbox: new MailboxStore(data, store.sharedRoot, database),
  browser: idleAgentBrowser,
  preferredProvider: "acp",
  offProviders: AGENT_PROVIDERS.filter((provider) => provider !== "acp"),
  credentials: { apiKey: () => null, customProviders: () => [], mcpServers: () => [], customAgents: () => configs },
});
try {
  await runCauseEffect(agents.initialize());
  const models = agents.listModels();
  const limit = (model: string) => agentTaskLimit({ provider: "acp", model }, 3, models);
  for (const id of ["parallel/fast", "parallel/deep", "serial/fast", "malformed/fast", "fallback/default"]) {
    assert.ok(
      models.some((model) => model.id === id),
      id,
    );
  }
  assert.equal(limit("parallel/fast"), 3);
  assert.equal(limit("parallel/deep"), 3);
  assert.equal(limit("parallel/unknown"), 1);
  assert.equal(limit("serial/fast"), 1);
  assert.equal(limit("malformed/fast"), 1);
  assert.equal(limit("fallback/default"), 3);
  assert.equal(agentTaskLimit({ provider: "acp", model: "parallel/fast", taskLimit: 2 }, 3, models), 2);
  assert.equal(agentTaskLimit({ provider: "acp", model: "parallel/fast" }, 3), 1);
  assert.equal(agentTaskLimit({ provider: "codex" }, 3), 3);
  for (const route of Object.values(AGENT_TASK_LIMIT_ROUTES)) {
    const codec = AGENT_TASK_LIMIT_CODECS.get(route);
    assert.ok(codec);
    for (const settings of [{ taskLimit: null }, { taskLimit: 2, concurrentTurns: true }]) {
      assert.deepEqual(decodeAgentTaskLimitSettings(codec.response(200, settings)), settings);
    }
  }

  const create = (model: string) =>
    runCauseEffect(
      agents.createAgent({
        name: model,
        description: "Tests concurrent turns.",
        avatarSeed: "parallel",
        avatarHue: null,
        quietStart: true,
        initialMessage: "Ready",
        provider: "acp",
        model,
      }),
    );
  const serial = await create("serial/fast");
  assert.equal(agents.listTasks(serial.id).limit, 1);
  const { id: agentId } = await create("parallel/fast");
  await runCauseEffect(agents.updateAgent({ agentId, taskLimit: 2 }));
  assert.equal(agents.listTasks(agentId).limit, 2);
  // The fake waits for both prompts and answers them in reverse order.
  const first = await runCauseEffect(agents.startTask({ agentId, text: "pair:first" }));
  const state = (id: string) => agents.listTasks(agentId).tasks.find((task) => task.id === id);
  await waitForProvider("the first task to run", () => state(first.id)?.state === "running", 7000);
  const other = await runCauseEffect(
    agents.startTask({ agentId, text: "serial", model: { provider: "acp", model: "serial/fast" } }),
  );
  await waitForProvider("the serial override to wait", () => state(other.id)?.hold === "one-turn", 3000);
  const second = await runCauseEffect(agents.startTask({ agentId, text: "pair:second" }));
  assert.notEqual(first.id, second.id);
  const replies = (id: string) =>
    agents
      .readTask(agentId, id)
      .messages.filter((m) => m.author === "assistant")
      .map((m) => m.text);
  await waitForProvider("both task replies", () => replies(first.id).length && replies(second.id).length, 7000);
  assert.match(replies(first.id).join(""), /pair:first$/);
  assert.doesNotMatch(replies(first.id).join(""), /pair:second/);
  assert.match(replies(second.id).join(""), /pair:second$/);
  assert.doesNotMatch(replies(second.id).join(""), /pair:first/);
  await waitForProvider("the serial override to resume", () => state(other.id)?.outcome === "completed", 7000);
  process.stdout.write("ACP concurrency checks passed\n");
} finally {
  await runCauseEffect(agents.stop());
  database.close();
  await rm(root, { recursive: true, force: true });
}
