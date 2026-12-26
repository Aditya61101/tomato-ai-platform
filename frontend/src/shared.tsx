import { useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type UIEvent } from "react";
import { Copy } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Api } from "./api";
export { Button };
export function Panel({
  title,
  action,
  children,
}: {
  title: string;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="panel">
      <div className="flex flex-wrap gap-3 items-center justify-between mb-5">
        <h2>{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}
export function Table({
  headers,
  rows,
}: {
  headers: string[];
  rows: ReactNode[][];
}) {
  return rows.length ? (
    <div className="overflow-x-auto">
      <table>
        <thead>
          <tr>
            {headers.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j}>{v}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <p className="empty">No records in this view.</p>
  );
}
export function State({
  q,
}: {
  q: { isPending: boolean; error: Error | null };
}) {
  return q.error ? (
    <p role="alert">{q.error.message}</p>
  ) : q.isPending ? (
    <p className="empty">Loading…</p>
  ) : null;
}
export function Modal({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
}) {
  return (
    <Dialog
      open
      onOpenChange={(v) => {
        if (!v) close();
      }}
    >
      <DialogContent className="sm:max-w-3xl max-h-[90dvh] overflow-auto p-4 sm:p-6">
        <DialogTitle className="pr-7">{title}</DialogTitle>
        <DialogDescription className="sr-only">
          Tomato operator controls
        </DialogDescription>
        {children}
      </DialogContent>
    </Dialog>
  );
}
export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [status, setStatus] = useState("");
  useEffect(() => setStatus(""), [text]);
  return <span className="inline-flex min-w-0 max-w-full flex-wrap items-center gap-2">
    <Button type="button" size="sm" variant="outline" onClick={async () => {
      try {
        await navigator.clipboard.writeText(text);
        setStatus("Copied");
      } catch {
        setStatus("Clipboard unavailable. Select and copy the text manually.");
      }
    }}><Copy size={14} />{label}</Button>
    <small role="status">{status}</small>
  </span>;
}
export function Json({ data }: { data: unknown }) {
  const text = JSON.stringify(data, null, 2) ?? "";
  return <div className="grid gap-2 min-w-0">
    <div className="flex justify-end"><CopyButton text={text} label="Copy JSON" /></div>
    <pre>{text}</pre>
  </div>;
}
export function useConversationScroll(content: unknown) {
  const log = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  useLayoutEffect(() => {
    if (following.current && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [content]);
  return {
    log,
    followLatest: () => { following.current = true; },
    trackScroll: ({ currentTarget }: UIEvent<HTMLDivElement>) => {
      const { scrollHeight, clientHeight, scrollTop } = currentTarget;
      following.current = scrollHeight - clientHeight - scrollTop <= 16;
    },
  };
}
export function Editor({ initial }: { initial: unknown }) {
  const [text, setText] = useState(JSON.stringify(initial, null, 2));
  return (
    <div className="grid gap-2">
      <label>
        JSON
        <textarea required name="json" rows={10} value={text}
          onChange={e => setText(e.target.value)} />
      </label>
      <div className="flex justify-end"><CopyButton text={text} label="Copy JSON" /></div>
    </div>
  );
}
export function Form({
  children,
  label,
  path,
  method = "POST",
  build,
  done,
  idempotent = false,
}: {
  children: ReactNode;
  label: string;
  path: string;
  method?: string;
  build: (d: Record<string, string>) => unknown;
  done: (result: { api_key?: string; id: string }) => void;
  idempotent?: boolean;
}) {
  const api = useContext(Api),
    cache = useQueryClient();
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [key] = useState(() => crypto.randomUUID());
  return (
    <form
      className="grid gap-4 min-w-0"
      onSubmit={async (e) => {
        e.preventDefault();
        if (busy) return;
        setBusy(true);
        setError("");
        try {
          const data = build(
            Object.fromEntries(new FormData(e.currentTarget)) as Record<
              string,
              string
            >,
          );
          if (data === undefined) return;
          const result = await api.request<{ api_key?: string; id: string }>(
            path,
            method,
            data,
            idempotent ? key : undefined,
          );
          void cache.invalidateQueries();
          done(result);
        } catch (e) {
          setError(e instanceof Error ? e.message : "Unable to save");
        } finally {
          setBusy(false);
        }
      }}
    >
      {children}
      {error && <p role="alert">{error}</p>}
      <Button disabled={busy} className="justify-self-start">
        {busy ? "Saving…" : label}
      </Button>
    </form>
  );
}
