import { useEffect, useRef, useState, useCallback } from "react";
import { X, Loader2, Send } from "lucide-react";
import type { ChatMessage, Task, ToolCall, Decision, ApprovalAnswer, InterruptEventMsg } from "../types";
import { MessageBubble } from "./MessageBubble";
import { InterruptPanel } from "./InterruptDialog";
import { extractionTargetId, findExtractionTarget } from "../extraction";
import {
  FAILED_BEFORE_RESULT,
  STOPPED_BEFORE_RESULT,
  findAnnouncedCall,
  findEndedCall,
  settleRunningCalls,
} from "../toolCards";

interface TaskDetailModalProps {
  taskId: string;
  onClose: () => void;
}

const TERMINAL = new Set(["done", "failed", "cancelled"]);

/** One line saying what the human answered at the review gate (core #233). */
function summarizeDecisions(raw: unknown): string {
  const list = Array.isArray(raw) ? (raw as Partial<Decision>[]) : [];
  const parts = list.map((d) => {
    const msg = typeof d?.message === "string" ? d.message.trim() : "";
    switch (d?.type) {
      case "approve":
        return "Approved";
      case "reject":
        return msg ? `Rejected: ${msg}` : "Rejected";
      case "edit":
        return d.edited_action?.name ? `Edited ${d.edited_action.name}` : "Edited";
      case "respond":
        return msg || "Responded";
      default:
        return "";
    }
  });
  const text = parts.filter(Boolean).join("; ");
  return text || "Answered the review";
}

/** Reduce a task's raw event transcript into chat messages (a compact version
 *  of the live chat reducer) so we can render it with the same MessageBubble. */
function reduceEvents(events: Record<string, unknown>[], state?: string): ChatMessage[] {
  let msgs: ChatMessage[] = [];
  let counter = 0;
  const pushAssistant = (): ChatMessage => {
    const m: ChatMessage = { id: `a${counter++}`, role: "assistant", content: "", toolCalls: [] };
    msgs.push(m);
    return m;
  };
  const lastAssistant = (): ChatMessage | null => {
    const m = msgs[msgs.length - 1];
    return m && m.role === "assistant" ? m : null;
  };

  let lastEnded: { id: string; name: string } | null = null;
  // Where the current turn starts: after the latest follow-up. An answer to the
  // review gate is shown as a user bubble but continues the same turn.
  let turnStart = 0;
  for (const e of events) {
    const type = e.type as string;
    if (type === "content") {
      let m = lastAssistant();
      if (!m || m.toolCalls.length > 0) m = pushAssistant(); // new bubble after tools
      m.content += (e.content as string) || "";
    } else if (type === "reasoning") {
      // Same placement as the live chat: above the answer that follows (gh #196).
      let m = lastAssistant();
      if (!m || m.toolCalls.length > 0 || m.content) m = pushAssistant();
      m.reasoning = (m.reasoning ?? "") + ((e.content as string) || "");
    } else if (type === "tool_start") {
      // A resumed task re-announces the call it paused in (same id): keep one card.
      // Only a running card since the last follow-up counts (gh #239).
      const known = findAnnouncedCall(msgs, e.id as string, turnStart);
      if (known) {
        // Approved with edits: show the arguments that ran.
        const tc = msgs[known[0]].toolCalls[known[1]];
        tc.name = (e.name as string) ?? tc.name;
        tc.args = (e.args as Record<string, unknown>) ?? tc.args;
        continue;
      }
      const m = lastAssistant() || pushAssistant();
      const tc: ToolCall = {
        id: e.id as string,
        name: e.name as string,
        args: (e.args as Record<string, unknown>) || {},
        status: "running",
      };
      m.toolCalls.push(tc);
    } else if (type === "tool_end") {
      lastEnded = { id: e.id as string, name: e.name as string };
      const hit = findEndedCall(msgs, e.id as string, turnStart);
      if (hit) {
        const tc = msgs[hit[0]].toolCalls[hit[1]];
        tc.status = (e.status as ToolCall["status"]) || "success";
        tc.result = e.result as string | undefined;
        tc.errorMessage = (e.error_message as string | null) ?? null;
        tc.durationMs = (e.duration_ms as number | null) ?? null;
      }
    } else if (type === "user") {
      // A follow-up the human sent on this task (core #233).
      const text = ((e.content as string) || "").trim();
      if (text) {
        msgs.push({ id: `u${counter++}`, role: "user", content: text, toolCalls: [] });
        turnStart = msgs.length;
      }
    } else if (type === "resume") {
      // The human's answer to the review gate (core #233).
      msgs.push({
        id: `u${counter++}`,
        role: "user",
        content: summarizeDecisions(e.decisions),
        toolCalls: [],
      });
    } else if (type === "error" || type === "cancelled") {
      // The turn ended: a call still running gets no tool_end (gh #263).
      msgs = settleRunningCalls(msgs, type === "error" ? FAILED_BEFORE_RESULT : STOPPED_BEFORE_RESULT);
    } else if (type === "extraction") {
      // Same pairing as the live chat: by id, not "the last card" (extraction.ts).
      const name = e.tool_name as string;
      const hit = findExtractionTarget(
        msgs,
        name,
        extractionTargetId(e.id as string | undefined, name, lastEnded)
      );
      if (hit) {
        msgs[hit[0]].toolCalls[hit[1]].extraction = {
          extracted_type: e.extracted_type as string,
          data: e.data,
        };
      }
    }
  }
  // A failed or cancelled task is over, even if its log has no terminal frame.
  if (state === "failed") msgs = settleRunningCalls(msgs, FAILED_BEFORE_RESULT);
  if (state === "cancelled") msgs = settleRunningCalls(msgs, STOPPED_BEFORE_RESULT);
  return msgs.filter((m) => m.content.trim() || m.toolCalls.length || m.reasoning?.trim());
}

export function TaskDetailModal({ taskId, onClose }: TaskDetailModalProps) {
  const [task, setTask] = useState<Task | null>(null);
  const [events, setEvents] = useState<Record<string, unknown>[]>([]);
  const [followup, setFollowup] = useState("");
  const [busy, setBusy] = useState(false);
  // Why the server refused the last review answer (core #227), shown by the gate.
  const [resumeError, setResumeError] = useState<string | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);

  const refresh = useCallback(async () => {
    try {
      const [t, ev] = await Promise.all([
        fetch(`/api/tasks/${taskId}`).then((r) => (r.ok ? r.json() : null)),
        fetch(`/api/tasks/${taskId}/events`).then((r) => (r.ok ? r.json() : [])),
      ]);
      setTask(t);
      setEvents(ev);
    } catch (err) {
      console.error("Failed to load task detail:", err);
    }
  }, [taskId]);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, 1500);
    return () => clearInterval(id);
  }, [refresh]);

  // Autoscroll as new events stream in.
  useEffect(() => {
    bodyRef.current?.scrollTo({ top: bodyRef.current.scrollHeight });
  }, [events.length]);

  const post = async (path: string, body: unknown) => {
    setBusy(true);
    try {
      await fetch(`/api/tasks/${taskId}/${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      await refresh();
    } finally {
      setBusy(false);
    }
  };

  const respond = async (decisions: ApprovalAnswer) => {
    setResumeError(null);
    setBusy(true);
    try {
      const res = await fetch(`/api/tasks/${taskId}/resume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decisions }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        setResumeError(body?.detail ? String(body.detail) : `Resume failed (${res.status})`);
      }
      await refresh();
    } finally {
      setBusy(false);
    }
  };
  const sendFollowup = async () => {
    if (!followup.trim()) return;
    const msg = followup.trim();
    setFollowup("");
    await post("message", { message: msg });
  };

  // Escape closes the window, as in the other popovers, unless there is typing to lose.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const box = e.target as HTMLInputElement | HTMLTextAreaElement;
      if (e.key === "Escape" && !e.isComposing && !(/^(INPUT|TEXTAREA)$/.test(box.tagName) && box.value))
        onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const messages = reduceEvents(events, task?.state);
  const isReview = task?.state === "review_needed";
  const isTerminal = task ? TERMINAL.has(task.state) : false;
  // The task stores the interrupt event it paused on; render it like the chat does.
  const interrupt: InterruptEventMsg | null = task?.interrupt
    ? {
        type: "interrupt",
        action_requests: (task.interrupt.action_requests as InterruptEventMsg["action_requests"]) ?? [],
        review_configs: (task.interrupt.review_configs as InterruptEventMsg["review_configs"]) ?? [],
        allowed_decisions: (task.interrupt.allowed_decisions as string[]) ?? [],
        interrupts: task.interrupt.interrupts as InterruptEventMsg[] | undefined,
      }
    : null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={onClose}>
      <div
        className="w-[min(720px,92vw)] h-[min(80vh,720px)] flex flex-col rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-4 h-12 border-b border-[var(--color-border)] shrink-0">
          <div className="min-w-0">
            <div className="text-sm font-medium text-[var(--color-text)] truncate">
              {task?.title || "Task"}
            </div>
            <div className="text-[11px] text-[var(--color-text-muted)] flex items-center gap-1.5">
              {task && !isTerminal && <Loader2 size={11} className="animate-spin" />}
              {task?.state || "loading…"}
            </div>
          </div>
          <button onClick={onClose} className="p-1 rounded hover:bg-[var(--color-surface-3)] text-[var(--color-text-secondary)]">
            <X size={16} />
          </button>
        </div>

        {/* Body */}
        <div ref={bodyRef} className="flex-1 overflow-y-auto p-4 space-y-3">
          {task?.prompt && (
            <MessageBubble
              message={{ id: "prompt", role: "user", content: task.prompt, toolCalls: [] }}
              showLabel={false}
            />
          )}
          {messages.map((m) => (
            <MessageBubble key={m.id} message={m} agentName="Task agent" />
          ))}
          {task?.error && <div className="text-xs text-red-500">{task.error}</div>}
          {/* A paused task's review gate below says what it's waiting for. */}
          {messages.length === 0 && !task?.error && !isReview && (
            <div className="text-xs text-[var(--color-text-muted)]">
              {isTerminal ? "No stream output." : "Waiting for the agent…"}
            </div>
          )}
        </div>

        {/* Review gate */}
        {/* What the agent asked, with a control for each decision it allows
            (approve, reject, edit, respond), the same panel as the chat (gh #198). */}
        {isReview && (
          <div className="px-4 py-3 border-t border-[var(--color-border)] bg-[var(--color-surface-2)] shrink-0 max-h-[50%] overflow-y-auto">
            <div className="text-[11px] text-[var(--color-text-muted)] mb-2">
              This task is paused for your decision.
            </div>
            <InterruptPanel
              interrupt={
                interrupt ?? { type: "interrupt", action_requests: [], review_configs: [], allowed_decisions: [] }
              }
              onRespond={respond}
              disabled={busy}
            />
            {resumeError && (
              <div role="alert" className="mt-2 text-xs text-red-500">
                {resumeError}
              </div>
            )}
          </div>
        )}

        {/* Follow-up (talk back to a finished task) */}
        {isTerminal && task?.state !== "cancelled" && (
          <div className="px-4 py-3 border-t border-[var(--color-border)] shrink-0">
            <div className="flex gap-2">
              <input
                className="flex-1 px-2.5 py-1.5 text-xs rounded-md bg-[var(--color-surface-2)] border border-[var(--color-border)] text-[var(--color-text)] placeholder:text-[var(--color-text-muted)] focus:outline-none focus:border-[var(--color-primary)]"
                placeholder="Send a follow-up to this task…"
                value={followup}
                onChange={(e) => setFollowup(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && sendFollowup()}
                disabled={busy}
              />
              <button
                onClick={sendFollowup}
                disabled={busy || !followup.trim()}
                className="px-2.5 py-1.5 rounded-md bg-[var(--color-primary)] text-white disabled:opacity-40 hover:opacity-90"
              >
                <Send size={13} />
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
