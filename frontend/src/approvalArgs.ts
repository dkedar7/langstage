/**
 * An action's arguments as a person reads and edits them (gh #269): text as text, with
 * real line breaks, and everything else as JSON. Plain logic, no React.
 */

export type Args = Record<string, unknown>;

/** The arguments as named values, or null when they are some other shape. */
export function namedArgs(args: unknown): Args | null {
  return args !== null && typeof args === "object" && !Array.isArray(args) ? (args as Args) : null;
}

/**
 * What kind of value a non-text argument is, shown beside its name so the number 5 and
 * the text "5" don't look alike. Text has none: it is the usual case.
 */
export function kindOf(value: unknown): string | null {
  if (typeof value === "string") return null;
  if (value === null) return "null";
  return Array.isArray(value) ? "list" : typeof value;
}

/** Text, or a character in it that would otherwise not be seen. */
export type Piece = { text: string } | { mark: string; name: string; raw: string };

// Control and format characters, odd spaces, blank letters, and spaces that end a line.
const UNSEEN =
  /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}ᅟᅠㅤﾠ]|(?! )\p{Zs}| +(?=\r?\n|$)/gu;
const PICTURE = /\p{Extended_Pictographic}[\p{Emoji_Modifier}️]*$/u;

const codePoint = (ch: string) =>
  `U+${(ch.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}`;

/**
 * Split text at the characters a reader can't see, each with a visible mark. The JSON
 * view showed some of them as escapes; plain text would hide them, and an approval must
 * show what will run.
 */
export function visiblePieces(text: string): Piece[] {
  const out: Piece[] = [];
  let last = 0;
  for (const m of text.matchAll(UNSEEN)) {
    const raw = m[0];
    const at = m.index;
    if (raw === "\n") continue;
    // The joiner inside one emoji (a family, a profession) is part of the picture.
    if (raw === "‍" && PICTURE.test(text.slice(Math.max(0, at - 8), at))) continue;
    if (at > last) out.push({ text: text.slice(last, at) });
    if (raw === "\t") out.push({ mark: "⇥", name: "Tab", raw });
    else if (raw === "\r") out.push({ mark: "␍", name: "Carriage return", raw });
    else if (raw[0] === " ") out.push({ mark: "·".repeat(raw.length), name: "Space at the end of a line", raw });
    else out.push({ mark: codePoint(raw), name: `Hidden character ${codePoint(raw)}`, raw });
    last = at + raw.length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

/** The hidden characters worth a warning while editing, where they can't be marked. */
export function hiddenCharacters(text: string): string[] {
  const marks = visiblePieces(text).flatMap((p) =>
    "mark" in p && p.mark.startsWith("U+") ? [p.mark] : []
  );
  return [...new Set(marks)];
}

/**
 * An edit in progress: a box per argument, or one box of JSON for everything (to add or
 * remove an argument). `text` holds what is in each box.
 */
export type ArgsEdit =
  | { mode: "fields"; args: Args; text: Record<string, string> }
  | { mode: "json"; text: string };

const json = (value: unknown) => JSON.stringify(value, null, 2);

export function jsonEdit(args: unknown): ArgsEdit {
  return { mode: "json", text: json(args ?? {}) };
}

/** The keys an action's name can be under, in the order they are read. */
export const NAME_KEYS = ["tool", "action", "name"] as const;
const DESCRIBED_KEYS = new Set([
  "args", "description", "tool_call_id", "interrupt_id", "allowed_decisions", "review_configs",
]);
const QUESTION_KEYS = ["question", "message", "prompt", "title"];

/**
 * What a request says besides its name and arguments. A graph's own
 * `interrupt({"question": "Refund?", "amount": 129.5})` names no action, so without this
 * its approval was a blank box above Approve (gh #279). `question` reads as the text;
 * `details` is every other value, for a named action too: in `{"action": "delete_customer",
 * "name": "Acme Corp"}` only `action` is the heading, and the name must still show (gh #283).
 */
export function requestText(action: object, name: string): { text: string; details?: Args } {
  const request = action as Args;
  const heading = NAME_KEYS.find((key) => request[key] != null);
  const toolCall = request.type === "tool_call"; // LangChain's own marks, not the graph's
  const details = Object.fromEntries(
    Object.entries(request).filter(
      ([key, value]) =>
        !DESCRIBED_KEYS.has(key) &&
        // The heading, and a second key that only repeats it.
        !((NAME_KEYS as readonly string[]).includes(key) &&
          (value == null || (heading !== undefined && value === request[heading]))) &&
        !(toolCall && (key === "type" || key === "id"))
    )
  );
  let text = "";
  if (typeof request.description === "string") text = shownDescription(request.description, name);
  else if (request.description != null) details.description = request.description;
  if (!text && !name) {
    const key = QUESTION_KEYS.find((k) => typeof details[k] === "string" && details[k]);
    if (key) {
      text = details[key] as string;
      delete details[key];
    }
  }
  return Object.keys(details).length ? { text, details } : { text };
}

/** Start an edit: a box per argument when there are named ones, else JSON. */
export function startEdit(args: unknown): ArgsEdit {
  const named = namedArgs(args);
  if (!named || Object.keys(named).length === 0) return jsonEdit(args);
  return {
    mode: "fields",
    args: named,
    text: Object.fromEntries(
      Object.entries(named).map(([k, v]) => [k, typeof v === "string" ? v : json(v)])
    ),
  };
}

export type EditResult =
  | { ok: true; args: Args }
  /** `key` is the argument at fault, or null for the JSON box. */
  | { ok: false; key: string | null; error: string };

const parseError = (err: unknown) =>
  `Not valid JSON: ${err instanceof Error ? err.message : String(err)}`;

/** The arguments an edit stands for, or what is wrong with it. */
export function editedArgs(edit: ArgsEdit): EditResult {
  if (edit.mode === "json") {
    try {
      const args = namedArgs(JSON.parse(edit.text));
      return args
        ? { ok: true, args }
        : { ok: false, key: null, error: 'The arguments must be a JSON object, like {"key": "value"}.' };
    } catch (err) {
      return { ok: false, key: null, error: parseError(err) };
    }
  }
  const entries: [string, unknown][] = [];
  for (const [key, before] of Object.entries(edit.args)) {
    const text = edit.text[key];
    if (typeof before === "string") {
      entries.push([key, keepLineEndings(before, text)]);
      continue;
    }
    try {
      entries.push([key, JSON.parse(text)]);
    } catch (err) {
      return { ok: false, key, error: parseError(err) };
    }
  }
  return { ok: true, args: Object.fromEntries(entries) };
}

/** A text box turns Windows line endings into plain ones; put them back after an edit. */
function keepLineEndings(before: string, after: string): string {
  if (after === before || !before.includes("\r\n") || /(^|[^\r])\n/.test(before)) return after;
  return after.replace(/\r?\n/g, "\r\n");
}

/**
 * The description without the raw arguments LangChain's HumanInTheLoopMiddleware adds by
 * default ("Tool: x\nArgs: {...}"): the name and the arguments are shown on their own.
 */
export function shownDescription(description: string | undefined, name: string): string {
  if (!description) return "";
  const at = description.indexOf(`\n\nTool: ${name}\nArgs: {`);
  return at >= 0 && description.endsWith("}") ? description.slice(0, at) : description;
}
