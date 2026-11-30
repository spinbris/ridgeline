/**
 * The page's side of the what-if session. Loads the period's sample when the page mounts (never
 * on another page), then re-runs it whenever the levers change, keeping only the newest answer.
 */
"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { Levers, WhatIf } from "@/lib/sandbox/cpm";
import { createHandler, type Reply, type Request, type SandboxMeta } from "@/lib/sandbox/protocol";

export type SandboxState =
  | { kind: "loading" }
  | { kind: "refused"; reason: string }
  | { kind: "ready"; meta: SandboxMeta; baseline: WhatIf; whatIf: WhatIf; running: boolean };

export function useSandbox(url: string | null, plannedFinish: string): {
  state: SandboxState;
  run: (levers: Levers) => void;
} {
  const [state, setState] = useState<SandboxState>({ kind: "loading" });
  const send = useRef<((m: Request) => void) | null>(null);
  const latest = useRef(0);

  useEffect(() => {
    if (!url) {
      setState({ kind: "refused", reason: "this period has no what-if sample" });
      return;
    }
    setState({ kind: "loading" });
    let alive = true;
    const onReply = (r: Reply) => {
      if (!alive) return;
      if (r.type === "refused") setState({ kind: "refused", reason: r.reason });
      else if (r.type === "ready") setState({ kind: "ready", meta: r.meta, baseline: r.baseline, whatIf: r.baseline, running: false });
      else if (r.id === latest.current)
        setState((s) => (s.kind === "ready" ? { ...s, whatIf: r.whatIf, running: false } : s));
    };

    let worker: Worker | null = null;
    if (typeof Worker !== "undefined") {
      worker = new Worker(new URL("./cpm.worker.ts", import.meta.url));
      worker.onmessage = (e: MessageEvent<Reply>) => onReply(e.data);
      worker.onerror = () => onReply({ type: "refused", reason: "the what-if re-run could not start in this browser" });
      send.current = (m) => worker?.postMessage(m);
    } else {
      const handle = createHandler();
      send.current = (m) => void handle(m).then((r) => r && onReply(r));
    }
    send.current({ type: "load", url, plannedFinish });
    return () => {
      alive = false;
      worker?.terminate();
      send.current = null;
    };
  }, [url, plannedFinish]);

  const run = useCallback((levers: Levers) => {
    const id = ++latest.current;
    setState((s) => (s.kind === "ready" ? { ...s, running: true } : s));
    send.current?.({ type: "run", id, levers });
  }, []);

  return { state, run };
}
