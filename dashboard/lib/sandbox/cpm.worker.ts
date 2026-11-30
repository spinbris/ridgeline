/**
 * The what-if worker (CPVIEW-01 stage D): runs `protocol.createHandler` off the page's thread,
 * because the removal table re-runs the schedule about a hundred times (a few seconds at 5,000
 * iterations). It exports nothing; the page talks to it only by message.
 */
import { createHandler, type Request } from "@/lib/sandbox/protocol";

const handle = createHandler();

self.onmessage = async (e: MessageEvent<Request>) => {
  const reply = await handle(e.data);
  if (reply) (self as unknown as Worker).postMessage(reply);
};
