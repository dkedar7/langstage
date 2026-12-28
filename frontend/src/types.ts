/**
 * TypeScript types mirroring langgraph-stream-parser event dataclasses.
 * Field names match event.to_dict() output from the library.
 */

// Server → Client events (match langgraph-stream-parser to_dict() output)
export type AgentEvent =
  | ContentEvent
  | ReasoningEvent
  | ProgressEvent
  | ToolStartEvent
  | ToolEndEvent
  | ExtractionEvent
  | InterruptEventMsg
  | UsageEventMsg
  | CompleteEvent
  | ErrorEvent
  | StateUpdateEvent
  | FileChangedEvent
  | CancelledEvent
  | SessionInitEvent
  | UserMessageEvent
  | SupersededEvent;

export interface ContentEvent {
  type: "content";
  content: string;
  role: string;
  node: string | null;
}

/** A chain-of-thought delta from a reasoning model, streamed apart from the answer. */
export interface ReasoningEvent {
  type: "reasoning";
  content: string;
  node: string | null;
}

/** What the agent says it is doing (LangGraph's `get_stream_writer()`); `text` is one line to show. */
export interface ProgressEvent {
  type: "progress";
  name: string;
  data: unknown;
  text: string;
  node: string | null;
}

export interface ToolStartEvent {
  type: "tool_start";
  id: string;
  name: string;
  args: Record<string, unknown>;
  node: string | null;
}

export interface ToolEndEvent {
  type: "tool_end";
  id: string;
  name: string;
  result: string;
  status: "success" | "error";
  error_message: string | null;
  duration_ms: number | null;
}

export interface ExtractionEvent {
  type: "extraction";
  /** The tool call's id, if the server sends one (langstage-core 1.0.36 does not). */
  id?: string;
  tool_name: string;
  extracted_type: string;
  data: unknown;
}

export interface InterruptEventMsg {
  type: "interrupt";
  action_requests: (ActionRequest | string)[];
  review_configs: ReviewConfig[];
  allowed_decisions: string[];
  /** Which approval this is; the answer is keyed by it when several are pending. */
  interrupt_id?: string | null;
  /** Every pending approval, when parallel branches each paused on one (gh #272). */
  interrupts?: InterruptEventMsg[];
}

/** A decision list, or, for several approvals, decision lists by `interrupt_id`. */
export type ApprovalAnswer = Decision[] | Record<string, Decision[]>;

/**
 * One thing an interrupt asks the human about. Agents name it differently:
 * `tool` (our own shape), `action` (the HumanInterrupt / `ask_user` shape) or
 * `name` (LangChain's HumanInTheLoopMiddleware). A bare `interrupt("...")` value
 * arrives as a plain string.
 */
export interface ActionRequest {
  tool?: string;
  action?: string;
  name?: string;
  tool_call_id?: string;
  args?: Record<string, unknown>;
  description?: string;
}

export interface ReviewConfig {
  allowed_decisions?: string[];
}

export interface CompleteEvent {
  type: "complete";
}

export interface ErrorEvent {
  type: "error";
  error: string;
}

export interface StateUpdateEvent {
  type: "state_update";
  node: string;
  key: string;
  value: unknown;
}

export interface UsageEventMsg {
  type: "usage";
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  node: string | null;
}

export interface FileChangedEvent {
  type: "file_changed";
  event: "created" | "modified" | "deleted";
  path: string;
}

export interface CancelledEvent {
  type: "cancelled";
}

export interface SessionInitEvent {
  type: "session_init";
  session_id: string;
}

export interface UserMessageEvent {
  type: "user_message";
  content: string;
}

/**
 * The last frame of a stream that another connection has replaced (gh #236):
 * the same window attaching again ("reconnected") or another window continuing
 * the conversation ("taken_over"). The stream ends after it.
 */
export interface SupersededEvent {
  type: "superseded";
  reason: string;
}

// Client → Server messages
export interface SendMessage {
  type: "message";
  content: string;
}

export interface SendInterruptResponse {
  type: "interrupt_response";
  decisions: ApprovalAnswer;
}

export interface SendCancel {
  type: "cancel";
}

export interface Decision {
  type: "approve" | "reject" | "edit" | "respond";
  edited_action?: { name: string; args: Record<string, unknown> };
  message?: string;
}

// UI state types
export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  /** Streamed `reasoning` deltas for this turn, shown as a collapsed "Thinking" block. */
  reasoning?: string;
  toolCalls: ToolCall[];
  isStreaming?: boolean;
  timestamp?: number;
  startedAt?: number;
  durationMs?: number;
}

export interface ToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "running" | "success" | "error";
  result?: string;
  errorMessage?: string | null;
  durationMs?: number | null;
  extraction?: {
    extracted_type: string;
    data: unknown;
  };
}

export interface TodoItem {
  content: string;
  status: "pending" | "in_progress" | "completed";
}

export interface CanvasItem {
  id: string;
  type: "dataframe" | "plotly" | "matplotlib" | "mermaid" | "image" | "html" | "markdown" | "section";
  // Present only when the tool was given one (gh #158).
  title?: string;
  data: unknown;
  file?: string;
  created_at?: string;
  level?: number;
  source_cell?: number;
  execution_count?: number;
}

export interface CronJob {
  id: string;
  name: string;
  cron: string;
  prompt: string;
  created_at: string;
  created_by: "user" | "agent";
  enabled: boolean;
  next_run: string | null;
  last_run: string | null;
  last_status: string | null;
  run_count: number;
  session_id: string;
}

export type TaskState =
  | "queued"
  | "ongoing"
  | "review_needed"
  | "done"
  | "failed"
  | "cancelled";

export interface Task {
  task_id: string;
  parent_id: string | null;
  title: string;
  prompt: string;
  agent_spec: string | null;
  state: TaskState;
  thread_id: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  result: string | null;
  artifacts: unknown[] | null;
  error: string | null;
  interrupt: Record<string, unknown> | null;
}

export interface FileEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number | null;
  children?: FileEntry[] | null;
}

/** One `GET /api/files/search` result (gh #238). `path` is workspace-relative, no leading "/". */
export interface FileSearchHit {
  path: string;
  name: string;
  is_dir: boolean;
}

/** Ask the chat input to insert mentions of these paths (the file browser's "Mention in chat"). */
export interface MentionRequest {
  paths: string[];
  seq: number;
}

export interface FilePreview {
  path: string;
  name: string;
  size: number;
  preview_type: "text" | "image" | "html" | "csv" | "pdf" | "binary";
  language?: string;
  mime?: string;
  data?: string;
  headers?: string[];
  rows?: Record<string, string>[];
  download_url?: string;
}

export interface AppConfig {
  title: string;
  subtitle: string;
  welcome_message: string;
  theme: "light" | "dark" | "auto";
  workspace_name: string;
  agent_name: string;
  icon_url: string;
  save_workflow_prompt: string;
  run_workflow_prompt: string;
  create_workflow_prompt: string;
  show_canvas: boolean;
  show_files: boolean;
}

export interface TokenUsage {
  input: number;
  output: number;
  total: number;
}

export interface TurnUsage {
  turn: number;
  input: number;
  output: number;
  total: number;
}

export type ConnectionStatus = "connecting" | "connected" | "disconnected" | "error";

// Past conversations (GET /api/conversations, gh #232)
export interface ConversationSummary {
  thread_id: string;
  title: string;
  updated_at: string | null;
  message_count: number;
  /** Waiting on a human approval. */
  paused: boolean;
  /** A turn is in flight in it right now. */
  running: boolean;
  /** A browser window is attached to it right now. */
  connected: boolean;
}

export interface ConversationList {
  available: boolean;
  reason?: string | null;
  can_delete: boolean;
  /** False for an in-memory checkpointer: the list lasts until the server stops. */
  durable: boolean;
  /** The first scan of a large database is still running; ask again for the rest. */
  indexing: boolean;
  total: number;
  conversations: ConversationSummary[];
}

export interface TranscriptToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "success" | "error" | "pending";
  result?: string;
  /** What the live `extraction` frame said for this call (gh #265). */
  extraction?: { extracted_type: string; data: unknown };
}

export interface TranscriptEntry {
  role: "user" | "assistant";
  content: string;
  reasoning?: string;
  tool_calls?: TranscriptToolCall[];
}

export interface ConversationDetail extends ConversationSummary {
  interrupt: InterruptEventMsg | null;
  messages: TranscriptEntry[];
}

/** A conversation shown read-only because it is busy somewhere else. */
export interface ViewedConversation {
  threadId: string;
  title: string;
  running: boolean;
  connected: boolean;
  /** Deleted (from another window) while it was being viewed. */
  gone?: boolean;
}
