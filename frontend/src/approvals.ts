import type { Decision, InterruptEventMsg } from "./types";

/**
 * Parallel branches can each pause for an approval (gh #272). The turn then sends one
 * `interrupt` frame per approval, and all of them are answered together, by id.
 */

/** Every approval an interrupt stands for, in the order they arrived. */
export function pendingApprovals(interrupt: InterruptEventMsg): InterruptEventMsg[] {
  return interrupt.interrupts?.length ? interrupt.interrupts : [interrupt];
}

/** The open approvals plus one more from the same turn (or a newer copy of one). */
export function addApproval(
  open: InterruptEventMsg | null,
  event: InterruptEventMsg
): InterruptEventMsg {
  if (!open || !event.interrupt_id) return event;
  const others = pendingApprovals(open).filter(
    (a) => a.interrupt_id && a.interrupt_id !== event.interrupt_id
  );
  return others.length ? { ...event, interrupts: [...others, event] } : event;
}

/**
 * Whether a typed reason reaches the agent with Reject. An approval request does (the
 * middleware's `review_configs`, or a payload with its own `allowed_decisions`); a plain
 * `interrupt("Send it?")` just gets `False`.
 */
export function takesReason(interrupt: InterruptEventMsg): boolean {
  return (
    (interrupt.review_configs ?? []).length > 0 ||
    interrupt.action_requests.some(
      (r) => typeof r === "object" && r !== null && "allowed_decisions" in r
    )
  );
}

/** What an answered approval says while the others wait: "Approved", "Rejected"... */
export function answerLabel(decisions: Decision[]): string {
  const types = new Set(decisions.map((d) => d.type));
  if (types.has("edit")) return "Approve with edits";
  if (types.has("respond")) return `Respond: ${decisions[0].message ?? ""}`;
  return types.has("reject") ? "Reject" : "Approve";
}
