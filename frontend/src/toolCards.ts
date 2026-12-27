import type { ChatMessage } from "./types";

/**
 * Which tool card a `tool_start` or `tool_end` frame belongs to (gh #239).
 *
 * A tool call's id is only unique within one model response. The keyless demo
 * agent gives every call the same id, and so do fake models and OpenAI-compatible
 * servers that number ids per response. The chat used to match frames to cards by
 * id across the whole conversation. A later turn that reused an id then got no
 * card, and its result was written into the earlier turn's card.
 *
 * Matching is now limited to the current turn (the messages after the last user
 * message; answering an approval doesn't add one, so a resumed turn is still the
 * same turn), and only a card that is still running can take another `tool_start`:
 * that is the resumed turn re-announcing the call it paused in (#200).
 */

/** Index of the first message of the current turn: the one after the last user message. */
export function currentTurnStart(messages: ChatMessage[]): number {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === "user") return i + 1;
  }
  return 0;
}

/** The most recent card with this id, from `from` on, that passes `ok`. */
function latest(
  messages: ChatMessage[],
  id: string,
  from: number,
  ok: (status: string) => boolean
): [number, number] | null {
  for (let i = messages.length - 1; i >= Math.max(0, from); i--) {
    const calls = messages[i].toolCalls;
    for (let j = calls.length - 1; j >= 0; j--) {
      if (calls[j].id === id && ok(calls[j].status)) return [i, j];
    }
  }
  return null;
}

const running = (status: string) => status === "running";
const any = () => true;

/**
 * The card a `tool_start` re-announces: a running card with the same id in the
 * current turn, or null when the frame starts a new call (and so a new card).
 */
export function findAnnouncedCall(
  messages: ChatMessage[],
  id: string,
  turnStart: number = currentTurnStart(messages)
): [number, number] | null {
  return latest(messages, id, turnStart, running);
}

/**
 * The messages with a re-announced call's card updated to what the frame says now,
 * or null when the frame starts a new call. Approving with edits announces the call
 * again with the arguments that will run (and possibly another tool name); the card
 * used to keep the original ones and show them as what ran.
 */
export function reannounceCall(
  messages: ChatMessage[],
  call: { id: string; name?: string; args?: Record<string, unknown> },
  turnStart: number = currentTurnStart(messages)
): ChatMessage[] | null {
  const hit = findAnnouncedCall(messages, call.id, turnStart);
  if (!hit) return null;
  const [i, j] = hit;
  const out = [...messages];
  out[i] = {
    ...out[i],
    toolCalls: out[i].toolCalls.map((tc, k) =>
      k === j ? { ...tc, name: call.name ?? tc.name, args: call.args ?? tc.args } : tc
    )
  };
  return out;
}

/**
 * The card a `tool_end` completes: the latest running card with that id in the
 * current turn, else the latest card with that id in the current turn, else a
 * running card with that id in an earlier turn. A finished card from an earlier
 * turn is never overwritten.
 */
export function findEndedCall(
  messages: ChatMessage[],
  id: string,
  turnStart: number = currentTurnStart(messages)
): [number, number] | null {
  return (
    latest(messages, id, turnStart, running) ??
    latest(messages, id, turnStart, any) ??
    latest(messages, id, 0, running)
  );
}

/* ── the collapsed card's argument preview (gh #243) ──────────────────────── */

const ARG_VALUE_CAP = 50;
const ARGS_PREVIEW_CAP = 100;

function previewValue(val: unknown): string {
  const str = typeof val === "string" ? val : JSON.stringify(val) ?? String(val);
  return str.replace(/\s+/g, " ").trim();
}

function cap(str: string, max: number): string {
  return str.length > max ? str.slice(0, max) + "…" : str;
}

/**
 * The arguments shown in a collapsed tool card's header, or `null` for none.
 *
 * It used to show only the first argument's value, so `add(a=17, b=25)` read as
 * `add (17)`. As in the terminal (langstage-cli #184): a one-argument call shows
 * its bare value (`read_file (docs/a.md)`), and a call with several shows them
 * all by name (`a=17, b=25`), each value capped at 50 characters. The whole
 * preview is capped at 100.
 */
export function argsPreview(args: Record<string, unknown> | null | undefined): string | null {
  if (!args || typeof args !== "object") return null;
  const entries = Object.entries(args);
  if (entries.length === 0) return null;
  if (entries.length === 1) {
    const only = entries[0][1];
    return only == null ? null : cap(previewValue(only), ARGS_PREVIEW_CAP);
  }
  const joined = entries.map(([k, v]) => `${k}=${cap(previewValue(v), ARG_VALUE_CAP)}`).join(", ");
  return cap(joined, ARGS_PREVIEW_CAP);
}

/** What a card says when its turn failed before the call returned (gh #263). */
export const FAILED_BEFORE_RESULT = "The turn failed before this call finished.";
/** What a card says when the turn was stopped before the call returned (gh #263). */
export const STOPPED_BEFORE_RESULT = "Stopped before it finished.";

/**
 * Settle every card that is still running once its turn has ended with an `error`
 * or `cancelled` frame: no `tool_end` will come for it, so it shows as an error
 * with `reason` instead of spinning forever (gh #263). Returns the same array when
 * nothing was running. An `interrupt` must not settle anything: the resumed turn
 * finishes the call it paused in (#200).
 */
export function settleRunningCalls(messages: ChatMessage[], reason: string): ChatMessage[] {
  let changed = false;
  const out = messages.map((m) => {
    if (!m.toolCalls.some((tc) => tc.status === "running")) return m;
    changed = true;
    return {
      ...m,
      toolCalls: m.toolCalls.map((tc) =>
        tc.status === "running" ? { ...tc, status: "error" as const, errorMessage: reason } : tc
      ),
    };
  });
  return changed ? out : messages;
}
