import { useEffect, useRef, useState } from "react";
import {
  Check,
  X,
  Pencil,
  Reply,
} from "lucide-react";
import type { ActionRequest, ApprovalAnswer, InterruptEventMsg, Decision } from "../types";
import { answerLabel, pendingApprovals, takesReason } from "../approvals";
import { editedArgs, requestText, startEdit, type ArgsEdit } from "../approvalArgs";
import { ArgsEditor, ArgsView } from "./ApprovalArgs";

interface InterruptPanelProps {
  interrupt: InterruptEventMsg;
  onRespond: (answer: ApprovalAnswer) => void;
  /** Disable every control, e.g. while a decision is being sent. */
  disabled?: boolean;
}

/**
 * An action request's name. Agents key it `tool`, `action` (the HumanInterrupt /
 * `ask_user` shape) or `name` (LangChain's HITL middleware); reading only `tool`
 * left the label blank for the other two (gh #195). A bare-string request has none.
 */
function actionLabel(action: ActionRequest | string): string {
  if (!isRequest(action)) return "";
  return String(action.tool ?? action.action ?? action.name ?? "");
}

/** A graph can `interrupt()` with any value: text, a number or a list names nothing. */
function isRequest(action: unknown): action is ActionRequest {
  return typeof action === "object" && action !== null && !Array.isArray(action);
}

/** What Edit opens: the arguments, or the values of a request that has none. */
function editable(action: ActionRequest | string): unknown {
  if (!isRequest(action)) return undefined;
  return action.args ?? requestText(action, actionLabel(action)).details;
}

/**
 * What an interrupt asks, and a control for each decision it allows. The chat's
 * approval dialog and a paused task on the Board both render this, so the Board
 * offers Respond and Edit when the interrupt allows them too (gh #198).
 *
 * When parallel branches each wait on an approval, there is one section per approval.
 * The answers go together, by id, once every section has one (gh #272).
 */
export function InterruptPanel(props: InterruptPanelProps) {
  const approvals = pendingApprovals(props.interrupt);
  if (approvals.length === 1) return <ApprovalSection {...props} interrupt={approvals[0]} />;
  // A different set of approvals starts over; a Board refresh of the same set doesn't.
  const ids = approvals.map((a) => a.interrupt_id).join(" ");
  return <ParallelApprovals key={ids} {...props} />;
}

function ParallelApprovals({ interrupt, onRespond, disabled = false }: InterruptPanelProps) {
  const approvals = pendingApprovals(interrupt);
  const [answers, setAnswers] = useState<Record<string, Decision[]>>({});
  const idOf = (i: number) => approvals[i].interrupt_id ?? String(i);
  const answered = approvals.filter((_, i) => idOf(i) in answers).length;

  const answer = (id: string, decisions: Decision[]) => {
    const next = { ...answers, [id]: decisions };
    setAnswers(next);
    if (approvals.every((_, i) => idOf(i) in next)) onRespond(next);
  };
  const reopen = (id: string) => {
    const next = { ...answers };
    delete next[id];
    setAnswers(next);
  };

  return (
    <div className="space-y-4">
      <p className="text-xs text-[var(--color-text-muted)]">
        {approvals.length} approvals are waiting. The agent continues once you have answered
        all of them ({answered} of {approvals.length} answered).
      </p>
      {approvals.map((approval, i) => {
        const id = idOf(i);
        return (
          <section
            key={id}
            aria-label={`Approval ${i + 1} of ${approvals.length}`}
            className="border-t border-[var(--color-border)] pt-3"
          >
            {id in answers && (
              <div className="flex items-center justify-between gap-2 text-xs text-[var(--color-text-secondary)]">
                <span className="min-w-0 truncate">
                  {approval.action_requests.map(actionLabel).filter(Boolean).join(", ") ||
                    `Approval ${i + 1}`}
                  {" · "}
                  <span className="text-[var(--color-text)]">{answerLabel(answers[id])}</span>
                </span>
                <button
                  disabled={disabled}
                  onClick={() => reopen(id)}
                  className="px-2 py-0.5 hover:text-[var(--color-text)] transition-colors disabled:opacity-40"
                >
                  Change
                </button>
              </div>
            )}
            {/* Kept mounted, so changing an answer brings back an edit in progress. */}
            <div hidden={id in answers}>
              <ApprovalSection
                interrupt={approval}
                onRespond={(decisions) => answer(id, decisions)}
                disabled={disabled}
              />
            </div>
          </section>
        );
      })}
    </div>
  );
}

interface ApprovalSectionProps extends Omit<InterruptPanelProps, "onRespond"> {
  onRespond: (decisions: Decision[]) => void;
}

function ApprovalSection({ interrupt, onRespond, disabled = false }: ApprovalSectionProps) {
  // Open edits by action index, and what is wrong with each (gh #267).
  const [edits, setEdits] = useState<Record<number, ArgsEdit>>({});
  const [editErrors, setEditErrors] = useState<
    Record<number, { key: string | null; error: string }>
  >({});
  const [response, setResponse] = useState("");
  const responseBox = useRef<HTMLInputElement>(null);
  // Without scrolling: the box is below the actions, and they should be read first.
  useEffect(() => responseBox.current?.focus({ preventScroll: true }), []);
  // An interrupt that names no verbs keeps the old Approve/Reject pair, so there is
  // always a way forward.
  const allowed = new Set(
    interrupt.allowed_decisions?.length ? interrupt.allowed_decisions : ["approve", "reject"]
  );
  const hasActions = interrupt.action_requests.length > 0;
  const editing = Object.keys(edits).length > 0;
  const canRespond = allowed.has("respond");
  const canGiveReason = allowed.has("reject") && takesReason(interrupt);
  // Typed text is never dropped: a button that can't send it waits until it is cleared
  // (gh #285). Approve used to answer "How many people?" with True, whatever was typed.
  const typed = response.trim();

  const openEdit = (idx: number) => {
    setEdits((prev) => ({ ...prev, [idx]: startEdit(editable(interrupt.action_requests[idx])) }));
  };

  const closeEdit = (idx: number) => {
    const drop = <T,>(prev: Record<number, T>) => {
      const next = { ...prev };
      delete next[idx];
      return next;
    };
    setEdits(drop);
    setEditErrors(drop);
  };

  // Approve sends an open edit as that action's `edit` decision and approves the
  // rest, so an edit is never dropped in favor of the original action (gh #267). An
  // edit that doesn't make sense (JSON that doesn't parse) sends nothing and says why.
  const handleApproveAll = () => {
    if (hasActions) {
      const errors: typeof editErrors = {};
      const decisions: Decision[] = interrupt.action_requests.map((action, idx) => {
        if (!(idx in edits)) return { type: "approve" as const };
        const result = editedArgs(edits[idx]);
        if (!result.ok) {
          errors[idx] = result;
          return { type: "approve" as const };
        }
        return {
          type: "edit" as const,
          edited_action: { name: actionLabel(action), args: result.args },
        };
      });
      setEditErrors(errors);
      if (Object.keys(errors).length === 0) onRespond(decisions);
    } else {
      // Fallback: send a single approve decision
      onRespond([{ type: "approve" }]);
    }
  };

  const canEdit = (action: ActionRequest | string) =>
    allowed.has("edit") && editable(action) !== undefined;

  const handleRejectAll = () => {
    const reject: Decision = typed ? { type: "reject", message: typed } : { type: "reject" };
    onRespond(hasActions ? interrupt.action_requests.map(() => reject) : [reject]);
  };

  // The agent asked a question (`respond` allowed): send the typed answer, one
  // decision per action request like Approve/Reject (gh #195).
  const handleRespond = () => {
    if (!typed) return;
    const answer: Decision = { type: "respond", message: typed };
    onRespond(hasActions ? interrupt.action_requests.map(() => answer) : [answer]);
  };

  return (
    <div className="space-y-3">
      {/* Actions */}
      <div className="space-y-3">
        {hasActions ? (
          interrupt.action_requests.map((action, idx) => (
            <div
              key={idx}
              className="border border-[var(--color-border)] rounded p-3"
            >
              {(actionLabel(action) || (canEdit(action) && !(idx in edits))) && (
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
                    {actionLabel(action)}
                  </span>
                  {canEdit(action) && !(idx in edits) && (
                    <button
                      disabled={disabled}
                      onClick={() => openEdit(idx)}
                      aria-label={`Edit ${actionLabel(action) || `action ${idx + 1}`}`}
                      className="flex items-center gap-1 px-2 py-0.5 text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text)] border border-[var(--color-border)] rounded hover:bg-[var(--color-surface-3)] transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                      <Pencil size={11} />
                      Edit
                    </button>
                  )}
                </div>
              )}
              {!isRequest(action) ? (
                // A bare `interrupt("...")` value: it is the whole request.
                <p className="text-sm text-[var(--color-text)] leading-relaxed whitespace-pre-wrap">
                  {typeof action === "string" ? action : JSON.stringify(action)}
                </p>
              ) : (
                <>
                  {requestText(action, actionLabel(action)).text && (
                    <p
                      className={`${
                        actionLabel(action)
                          ? "text-xs text-[var(--color-text-secondary)]"
                          : "text-sm text-[var(--color-text)]"
                      } mb-2 leading-relaxed whitespace-pre-wrap`}
                    >
                      {requestText(action, actionLabel(action)).text}
                    </p>
                  )}
                  {idx in edits ? (
                    <>
                    <ArgsEditor
                      edit={edits[idx]}
                      action={actionLabel(action) || `action ${idx + 1}`}
                      error={editErrors[idx]}
                      onChange={(edit) => {
                        setEdits((prev) => ({ ...prev, [idx]: edit }));
                        setEditErrors(({ [idx]: _, ...rest }) => rest);
                      }}
                      onError={(error) => setEditErrors((prev) => ({ ...prev, [idx]: error }))}
                      onDiscard={() => closeEdit(idx)}
                    />
                    {action.args != null && (
                      <ArgsView args={requestText(action, actionLabel(action)).details} />
                    )}
                    </>
                  ) : (
                    <>
                      <ArgsView args={action.args} />
                      <ArgsView args={requestText(action, actionLabel(action)).details} />
                    </>
                  )}
                </>
              )}
            </div>
          ))
        ) : (
          <div className="space-y-2">
            <p className="text-xs text-[var(--color-text-muted)] italic">
              The agent needs your approval to continue.
            </p>
            <pre className="bg-[var(--color-surface-3)] rounded p-2 text-xs overflow-x-auto whitespace-pre-wrap break-all text-[var(--color-text-muted)]">
              {JSON.stringify(interrupt, null, 2)}
            </pre>
          </div>
        )}
      </div>

      {/* Free-text answer, when the agent asked a question, or the reason for a Reject */}
      {(canRespond || canGiveReason) && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (canRespond) handleRespond();
          }}
          className="flex gap-2"
        >
          <input
            ref={canRespond ? responseBox : undefined}
            type="text"
            value={response}
            onChange={(e) => setResponse(e.target.value)}
            aria-label={canRespond ? "Your response" : "Reason for rejecting (optional)"}
            placeholder={canRespond ? "Type your response..." : "Reason, if you reject"}
            disabled={disabled}
            className="flex-1 min-w-0 px-2.5 py-1.5 text-xs bg-[var(--color-surface-3)] border border-[var(--color-border)] rounded focus:outline-none focus:border-[var(--color-text-muted)] text-[var(--color-text)] placeholder:text-[var(--color-text-muted)]"
          />
          {canRespond && (
            <button
              type="submit"
              disabled={disabled || !typed}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--color-text)] text-[var(--color-surface)] rounded hover:opacity-80 transition-opacity disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <Reply size={12} />
              Respond
            </button>
          )}
        </form>
      )}
      {typed && (
        <p role="status" className="text-xs text-[var(--color-text-muted)]">
          {canRespond && "Respond sends your text. "}
          {canGiveReason && "Reject sends it as the reason. "}
          To use {canGiveReason ? "Approve" : "the other buttons"}, clear it first.
        </p>
      )}

      {/* Buttons */}
      <div className="flex justify-end gap-2">
        {allowed.has("reject") && (
          <button
            disabled={disabled || (!!typed && !canGiveReason)}
            onClick={handleRejectAll}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-[var(--color-error)] border border-[var(--color-error)]/30 rounded hover:bg-[var(--color-error)] hover:text-white transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <X size={12} />
            Reject
          </button>
        )}
        {allowed.has("approve") && (
          <button
            disabled={disabled || !!typed}
            onClick={handleApproveAll}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--color-text)] text-[var(--color-surface)] rounded hover:opacity-80 transition-opacity disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <Check size={12} />
            {editing ? "Approve with edits" : "Approve"}
          </button>
        )}
      </div>
    </div>
  );
}

interface InterruptDialogProps {
  interrupt: InterruptEventMsg;
  onRespond: (answer: ApprovalAnswer) => void;
}

/** The chat's modal approval dialog: the {@link InterruptPanel} in an overlay. */
export function InterruptDialog({ interrupt, onRespond }: InterruptDialogProps) {
  const approvals = pendingApprovals(interrupt);
  const count = approvals.reduce((n, a) => n + a.action_requests.length, 0);
  // `interrupt("How many people?")`: nothing to approve, so don't point at Approve.
  const question = approvals.every(
    (a) =>
      a.allowed_decisions?.includes("respond") &&
      a.action_requests.length > 0 &&
      a.action_requests.every((r) => !actionLabel(r))
  );
  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4 backdrop-blur-sm">
      <div className="bg-[var(--color-surface)] rounded-lg shadow-xl border border-[var(--color-border)] max-w-2xl w-full max-h-[80vh] overflow-y-auto">
        {/* Header */}
        <div className="px-5 py-4 border-b border-[var(--color-border)]">
          <h3 className="text-sm font-semibold text-[var(--color-text)]">
            {question ? "The agent has a question" : "Action Requires Approval"}
          </h3>
          <p className="text-xs text-[var(--color-text-muted)] mt-0.5">
            {question
              ? "Answer it to continue"
              : count > 0
              ? `The agent wants to perform the following action${count > 1 ? "s" : ""}`
              : "The agent needs your approval to continue"}
          </p>
        </div>
        <div className="px-5 py-4">
          <InterruptPanel interrupt={interrupt} onRespond={onRespond} />
        </div>
      </div>
    </div>
  );
}
