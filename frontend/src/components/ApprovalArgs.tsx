import { useId, useState } from "react";
import {
  editedArgs,
  hiddenCharacters,
  jsonEdit,
  kindOf,
  namedArgs,
  startEdit,
  visiblePieces,
  type ArgsEdit,
} from "../approvalArgs";

/** Values longer than this start folded, with a button that says how much there is. */
const FOLD_LINES = 20;
const FOLD_CHARS = 1200;

const BOX =
  "w-full p-2 text-xs font-mono bg-[var(--color-surface-3)] border border-[var(--color-border)] rounded focus:outline-none focus:border-[var(--color-text-muted)] text-[var(--color-text)]";

/** Text as written, with the characters a reader can't see marked. */
function VisibleText({ text }: { text: string }) {
  return (
    <>
      {visiblePieces(text).map((piece, i) =>
        "text" in piece ? (
          piece.text
        ) : (
          <span key={i}>
            <span
              title={piece.name}
              className={
                piece.mark.startsWith("U+")
                  ? "select-none rounded px-0.5 bg-[var(--color-error)]/15 text-[var(--color-error)]"
                  : "select-none text-[var(--color-text-muted)] opacity-60"
              }
            >
              {piece.mark}
            </span>
            {piece.raw === "\t" && "\t"}
          </span>
        )
      )}
    </>
  );
}

function Value({ text, label }: { text: string; label: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const lines = text.split("\n").length;
  const long = lines > FOLD_LINES || text.length > FOLD_CHARS;
  const size = lines > FOLD_LINES ? `${lines} lines` : `${text.length.toLocaleString()} characters`;
  return (
    <div className="bg-[var(--color-surface-3)] rounded">
      <pre
        id={id}
        aria-label={label}
        className={`p-2 text-xs whitespace-pre-wrap break-words text-[var(--color-text)] ${
          long && !open ? "max-h-80 overflow-y-auto" : ""
        }`}
      >
        {text === "" ? (
          <span className="italic text-[var(--color-text-muted)]">empty</span>
        ) : (
          <VisibleText text={text} />
        )}
      </pre>
      {long && (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen(!open)}
          className="w-full px-2 py-1 text-left text-xs border-t border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors"
        >
          {open ? "Show less" : `Scroll to read it all, or show all ${size}`}
        </button>
      )}
    </div>
  );
}

function ArgLabel({ name, kind, htmlFor }: { name: string; kind: string | null; htmlFor?: string }) {
  const inner = (
    <>
      <VisibleText text={name} />
      {kind && (
        <>
          {" "}
          <span className="ml-0.5 font-normal text-[var(--color-text-muted)]">{kind}</span>
        </>
      )}
    </>
  );
  const className = "block mb-1 text-xs font-medium text-[var(--color-text-secondary)]";
  return htmlFor ? (
    <label htmlFor={htmlFor} className={className}>
      {inner}
    </label>
  ) : (
    <div className={className}>{inner}</div>
  );
}

/** What an action will run with: a row per argument, text as text (gh #269). */
export function ArgsView({ args }: { args: unknown }) {
  if (args === undefined || args === null) return null;
  const named = namedArgs(args);
  if (!named) return <Value text={JSON.stringify(args, null, 2)} label="Arguments" />;
  const entries = Object.entries(named);
  if (entries.length === 0) {
    return <p className="text-xs italic text-[var(--color-text-muted)]">No arguments.</p>;
  }
  return (
    <div className="space-y-2">
      {entries.map(([name, value]) => (
        <div key={name}>
          <ArgLabel name={name} kind={kindOf(value)} />
          <Value
            text={typeof value === "string" ? value : JSON.stringify(value, null, 2)}
            label={name}
          />
        </div>
      ))}
    </div>
  );
}

const rows = (text: string, most: number) => Math.min(most, Math.max(1, text.split("\n").length));

interface ArgsEditorProps {
  edit: ArgsEdit;
  /** The action's name, for the boxes' labels. */
  action: string;
  /** What was wrong when Approve was pressed, and with which argument. */
  error?: { key: string | null; error: string };
  onChange: (edit: ArgsEdit) => void;
  onError: (error: { key: string | null; error: string }) => void;
  onDiscard: () => void;
}

/** A box per argument, or all of them as JSON to add or remove one. */
export function ArgsEditor({ edit, action, error, onChange, onError, onDiscard }: ArgsEditorProps) {
  const id = useId();
  const errorText = (key: string | null) =>
    error && error.key === key ? (
      <p id={`${id}-error`} role="alert" className="mt-1 text-xs text-[var(--color-error)]">
        {error.error}
      </p>
    ) : null;
  // Switching carries the edit over, so it has to make sense first.
  const switchTo = (next: (args: unknown) => ArgsEdit) => {
    const result = editedArgs(edit);
    if (result.ok) onChange(next(result.args));
    else onError(result);
  };

  return (
    <div>
      {edit.mode === "json" ? (
        <>
          <textarea
            value={edit.text}
            rows={rows(edit.text, 20) + 1}
            spellCheck={false}
            onChange={(e) => onChange({ mode: "json", text: e.target.value })}
            aria-label={`Arguments of ${action} as JSON`}
            aria-invalid={error?.key === null}
            aria-describedby={error?.key === null ? `${id}-error` : undefined}
            className={BOX}
          />
          {errorText(null)}
        </>
      ) : (
        <div className="space-y-2">
          {Object.entries(edit.args).map(([name, value], i) => {
            const text = edit.text[name];
            const hidden = typeof value === "string" ? hiddenCharacters(text) : [];
            return (
              <div key={name}>
                <ArgLabel name={name} kind={kindOf(value)} htmlFor={`${id}-${i}`} />
                <textarea
                  id={`${id}-${i}`}
                  value={text}
                  rows={rows(text, 16)}
                  spellCheck={false}
                  onChange={(e) =>
                    onChange({ ...edit, text: { ...edit.text, [name]: e.target.value } })
                  }
                  aria-invalid={error?.key === name}
                  aria-describedby={error?.key === name ? `${id}-error` : undefined}
                  className={BOX}
                />
                {errorText(name)}
                {hidden.length > 0 && (
                  <p className="mt-1 text-xs text-[var(--color-error)]">
                    Has characters you can&apos;t see: {hidden.join(", ")}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
      <div className="flex items-center justify-between gap-2 mt-1">
        <span className="text-xs text-[var(--color-text-muted)]">Sent when you press Approve.</span>
        <span className="flex gap-1">
          <button
            type="button"
            onClick={() => switchTo(edit.mode === "json" ? startEdit : jsonEdit)}
            className="px-2 py-0.5 text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors"
          >
            {edit.mode === "json" ? "Edit as fields" : "Edit as JSON"}
          </button>
          <button
            type="button"
            onClick={onDiscard}
            className="px-2 py-0.5 text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors"
          >
            Discard edit
          </button>
        </span>
      </div>
    </div>
  );
}
