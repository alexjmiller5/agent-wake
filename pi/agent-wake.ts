import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { mkdtempSync, rmSync } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { createServer } from "node:net";
import { join } from "node:path";

// Rex tab naming, Rex lifecycle hooks and the exact-session wake inbox for Pi.
// Other extensions report a pending approval dialog with
// pi.events.emit("agent-wake:approval", 1) and -1 when it closes.
export default function agentWake(pi: ExtensionAPI) {
  let closeWakeInbox: (() => void) | undefined;
  let approvals = 0;
  let wakeStarting = false;
  let readWakeContext = false;
  let checkRexTitle = true;
  pi.events?.on("agent-wake:approval", (delta) => { approvals += Number(delta) || 0; });

  pi.on("session_start", async (_event, ctx) => {
    closeWakeInbox?.();
    delete process.env.AGENT_WAKE_PI_SOCKET;
    wakeStarting = false;
    readWakeContext = true;
    checkRexTitle = true;
    const session = ctx.sessionManager.getSessionFile();
    if (ctx.mode !== "tui" || !session || !process.env.REX_BLOCK) return;
    process.env.PI_SESSION_FILE = session;
    spawnSync("rex-close", ["register", "--agent", "pi"], { timeout: 6000, stdio: "ignore" });

    // macOS Unix sockets have a short path limit. mkdtemp creates a private directory.
    const directory = mkdtempSync("/tmp/pi-wake-");
    const path = join(directory, "inbox");
    const submitted = new Map<string, "accepted" | "uncertain">();
    let active = true;
    const server = createServer({ allowHalfOpen: true }, (socket) => {
      socket.setEncoding("utf8");
      socket.setTimeout(5000, () => socket.destroy());
      socket.on("error", () => socket.destroy());
      let body = "";
      socket.on("data", (chunk) => {
        body += chunk;
        if (body.length > 256 * 1024) socket.destroy();
      });
      socket.on("end", () => {
        try {
          const request = JSON.parse(body);
          if (!active || request.session !== session || ctx.sessionManager.getSessionFile() !== session) {
            socket.end("session-mismatch\n");
          } else if (request.id === undefined && request.text === undefined) {
            socket.end("ready\n");
          } else if (typeof request.id !== "string" || !/^[0-9a-f]{8}$/.test(request.id)
                     || typeof request.text !== "string" || !request.text.trim()) {
            socket.end("invalid\n");
          } else if (submitted.has(request.id)) {
            socket.end(`${submitted.get(request.id)}\n`);
          } else if (approvals || wakeStarting || !ctx.isIdle()) {
            socket.end("busy\n");
          } else {
            // Keep a receipt even if the send or its acknowledgement fails.
            submitted.set(request.id, "uncertain");
            wakeStarting = true;
            try {
              pi.sendUserMessage(request.text);
              submitted.set(request.id, "accepted");
              socket.end("accepted\n");
            } catch {
              wakeStarting = false;
              socket.end("uncertain\n");
            }
          }
        } catch {
          socket.end("invalid\n");
        }
      });
    });
    const close = () => {
      if (!active) return;
      active = false;
      server.close();
      rmSync(directory, { recursive: true, force: true });
      if (process.env.AGENT_WAKE_PI_SOCKET === path) delete process.env.AGENT_WAKE_PI_SOCKET;
    };
    closeWakeInbox = close;
    await new Promise<void>((resolve) => {
      server.on("error", () => {
        close();
        resolve();
      });
      server.listen(path, () => {
        process.env.AGENT_WAKE_PI_SOCKET = path;
        // The verifier connects back into this process. Let the event loop
        // serve the probe before the extension starts handling user input.
        const register = spawn("agent-wake", ["register-pi"], { stdio: "ignore" });
        register.on("error", () => {});
        resolve();
      });
    });
  });

  pi.on("agent_start", () => {
    spawnSync("agent-wake", ["rex-hook", "pi", "start"], { timeout: 10000, stdio: "ignore" });
  });
  pi.on("agent_settled", (_event, ctx) => {
    wakeStarting = false;
    if (ctx.isIdle()) {
      spawnSync("agent-wake", ["rex-hook", "pi", "stop"], { timeout: 10000, stdio: "ignore" });
    }
  });

  pi.on("session_shutdown", () => closeWakeInbox?.());

  pi.on("before_agent_start", (event, ctx) => {
    let extra = "";
    const sessionId = ctx.sessionManager?.getSessionId?.() ?? process.env.PI_SESSION_ID;
    if (checkRexTitle && ctx.mode === "tui" && process.env.REX_BLOCK && sessionId) {
      const title = spawnSync("rex-tab-title", ["--report-unnamed", "agent", "--resume-id", sessionId],
        { timeout: 3000, encoding: "utf8" });
      if (title.status === 0) {
        checkRexTitle = title.stdout.trim() === "unnamed";
        if (checkRexTitle) {
          extra += `\nOnce the original task is clear, choose two short Title Case words and run rex-tab-title task 'Short Title' --resume-id "$PI_SESSION_ID". Keep that title for the rest of the conversation.`;
        }
      }
    }
    if (readWakeContext && ctx.mode === "tui" && process.env.PI_SESSION_FILE) {
      readWakeContext = false;
      const wake = spawnSync("agent-wake", ["resume-context"], { timeout: 5000, encoding: "utf8" });
      if (wake.status === 0 && wake.stdout.trim()) extra += `\n\n${wake.stdout.trim()}`;
    }
    if (extra) return { systemPrompt: `${event.systemPrompt}${extra}` };
  });
}
