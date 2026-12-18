import { afterEach, expect, test } from "bun:test";
import agentWake from "./agent-wake.ts";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { connect } from "node:net";

const callerEnv = { ...process.env };
afterEach(() => { process.env = { ...callerEnv }; });

function bus() {
  const listeners = new Map<string, ((data: unknown) => void)[]>();
  return {
    on: (channel: string, fn: (data: unknown) => void) => { listeners.set(channel, [...(listeners.get(channel) ?? []), fn]); return () => {}; },
    emit: (channel: string, data: unknown) => listeners.get(channel)?.forEach((fn) => fn(data)),
  };
}

test("interactive Rex Pi receives the tab naming rule until the tab is named", () => {
  const bin = mkdtempSync(join(tmpdir(), "pi-rex-title-"));
  try {
    writeFileSync(join(bin, "rex-tab-title"), '#!/bin/sh\nprintf "%s" "$REX_TEST_TITLE_STATUS"\n', { mode: 0o700 });
    process.env.PATH = `${bin}:${process.env.PATH}`;
    process.env.REX_BLOCK = "block:fixture";
    process.env.PI_SESSION_ID = "00000000-0000-4000-8000-000000000001";
    process.env.REX_TEST_TITLE_STATUS = "unnamed";
    const handlers = new Map();
    agentWake({ on: (name: string, fn: unknown) => handlers.set(name, fn), events: bus() } as any);
    const prepare = handlers.get("before_agent_start");
    const event = { systemPrompt: "fixture" };
    expect(prepare(event, { mode: "tui" }).systemPrompt)
      .toContain('rex-tab-title task \'Short Title\' --resume-id "$PI_SESSION_ID"');
    process.env.REX_TEST_TITLE_STATUS = "";
    expect(prepare(event, { mode: "tui" })).toBeUndefined();
    expect(prepare(event, { mode: "print" })).toBeUndefined();
  } finally { rmSync(bin, { recursive: true, force: true }); }
});

test("Rex Pi inbox targets its exact session and waits for approval to finish", async () => {
  process.env.REX_BLOCK = "block:fixture";
  process.env.PATH = "/nonexistent";
  const handlers = new Map();
  const messages: string[] = [];
  const events = bus();
  agentWake({
    on: (name: string, fn: unknown) => handlers.set(name, fn), events,
    sendUserMessage: (message: string) => messages.push(message),
  } as any);
  const session = "/sessions/exact.jsonl";
  const ctx = { mode: "tui", isIdle: () => true,
    sessionManager: { getSessionId: () => "exact", getSessionFile: () => session } };
  try {
    await handlers.get("session_start")({}, ctx);
    const socketPath = process.env.AGENT_WAKE_PI_SOCKET;
    expect(socketPath).toBeTruthy();
    const send = (overrides: Record<string, unknown> = {}) => new Promise<string>((resolve, reject) => {
      const socket = connect(socketPath!);
      let response = "";
      socket.on("error", reject);
      socket.on("data", (data) => { response += data; });
      socket.on("end", () => resolve(response.trim()));
      socket.end(JSON.stringify({ session, id: "ae123456", text: "Check the review", ...overrides }));
    });
    expect(await send({ session: "/sessions/different.jsonl" })).toBe("session-mismatch");
    events.emit("agent-wake:approval", 1);
    expect(await send()).toBe("busy");
    expect(messages).toEqual([]);
    events.emit("agent-wake:approval", -1);
    expect(await send()).toBe("accepted");
    expect(await send()).toBe("accepted");
    expect(messages).toEqual(["Check the review"]);
  } finally {
    await handlers.get("session_shutdown")({}, ctx);
  }
});
