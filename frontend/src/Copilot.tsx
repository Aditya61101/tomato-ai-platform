import { useContext, useRef, useState } from "react";
import { Bot, Send, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { Api, ApiError, useRead } from "./api";
import { Button, Json, CopyButton, useConversationScroll } from "./shared";

type Reply = {
  answer: string;
  tools: { name: string; arguments: unknown; latency_ms: number; result: unknown }[];
  gateway_request_ids: string[];
};
type FailedTurn = { message: string; code?: string; referenceId?: string; gatewayRequestIds: string[] };
type Turn = { question: string; response?: Reply; error?: FailedTurn };
const prompts = [
  "Which team spent the most yesterday?",
  "Compare provider costs over the last seven days.",
  "What was our error rate in the last 24 hours?",
];

export function Copilot() {
  const api = useContext(Api);
  const cache = useQueryClient();
  const quota = useRead<{chat_limit:number;remaining:number}>(api.demo ? "/session" : "");
  const exhausted = api.demo && quota.data?.remaining === 0;
  const [id, changeId] = useState(() => crypto.randomUUID());
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, write] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { log, followLatest, trackScroll } = useConversationScroll(turns);
  const input = useRef<HTMLTextAreaElement>(null);
  async function send(text: string) {
    const question = text.trim();
    if (busy || exhausted || !question) return;
    followLatest();
    const previous = turns.slice(-19);
    setTurns([...previous, { question }]);
    write("");
    input.current?.focus();
    setError("");
    setBusy(true);
    try {
      const response = await api.request<Reply>("/mcp/chat", "POST", {
        conversation_id: id, message: question,
      });
      setTurns([...previous, { question, response }]);
    } catch (e) {
      setTurns([...previous, { question, error: {
        message: e instanceof Error ? e.message : "Request failed",
        code: e instanceof ApiError ? e.code : undefined,
        referenceId: e instanceof ApiError ? e.referenceId : undefined,
        gatewayRequestIds: e instanceof ApiError ? e.gatewayRequestIds : [],
      } }]);
    } finally {
      if (api.demo) void cache.invalidateQueries({queryKey:["/session"]});
      setBusy(false);
    }
  }
  async function clear() {
    setBusy(true);
    try {
      await api.request("/mcp/chat", "DELETE", { conversation_id: id });
      changeId(crypto.randomUUID());
      setTurns([]);
      setError("");
      write("");
    } catch {
      setError("Could not clear memory. Please retry.");
    } finally {
      setBusy(false);
    }
  }
  return <section className="panel flex flex-col gap-4 min-w-0">
    <div className="flex items-center justify-between gap-3 flex-wrap">
      <span className="text-sm text-muted-foreground">{api.demo ? "All demo teams" : "Platform-wide"} · Read-only · Context expires after 30 minutes idle</span>
      <Button variant="outline" disabled={busy || !turns.length} onClick={clear}><Trash2 />Clear chat</Button>
    </div>
    {api.demo && <p role="status" className="text-sm">{quota.data ? `${quota.data.remaining} of ${quota.data.chat_limit} questions remaining` : "Checking session quota…"}</p>}
    {exhausted && <p className="text-sm">All session questions used. Sign out and start a new demo session. Clearing chat does not reset the quota.</p>}
    <div ref={log} role="log" aria-label="Conversation" tabIndex={0} onScroll={trackScroll} className="overflow-y-auto overscroll-y-contain h-[48dvh] space-y-5 py-2">
      {!turns.length && <div className="max-w-xl mx-auto grid gap-3 py-6">
        <Bot className="text-emerald-800" size={32} />
        <h2>Ask about your gateway</h2>
        {(api.demo ? ["Which team spent the most in the last seven days?", ...prompts.slice(1)] : prompts).map(p => <button key={p} disabled={busy || exhausted} onClick={() => send(p)}
          className="text-left border rounded-xl p-3 hover:bg-emerald-50">{p}</button>)}
      </div>}
      {turns.map(({question, response, error}, i) => <div key={i} className="space-y-3">
        <div className="ml-auto w-fit max-w-[88%] bg-[#17453c] text-white rounded-2xl p-3 whitespace-pre-wrap break-words">{question}</div>
        {error ? <div className="max-w-3xl grid gap-2">
          <p role="alert">{error.message}</p>
          {error.code && <small className="text-muted-foreground">Failure code: {error.code}</small>}
          {error.referenceId && <div className="flex flex-wrap items-center gap-2 text-sm">
            <span>Support reference</span><code className="break-all">{error.referenceId}</code>
            <CopyButton text={error.referenceId} label="Copy reference" />
          </div>}
          {error.gatewayRequestIds.map((rid, index) => <div key={rid + index} className="flex flex-wrap items-center gap-2 text-sm">
            <span>Gateway request ID</span><code className="break-all">{rid}</code>
            <CopyButton text={rid} label="Copy request ID" />
          </div>)}
        </div> : response ? <div className="max-w-3xl grid gap-2">
          <p className="whitespace-pre-wrap break-words">{response.answer}</p>
          <CopyButton text={response.answer} label="Copy answer" />
          {(response.tools.length > 0 || response.gateway_request_ids.length > 0) ? <details className="text-sm min-w-0">
            <summary className="cursor-pointer text-muted-foreground">
              {response.tools.map(t => t.name + " · " + t.latency_ms + " ms").join(", ") || "No tool used"} · {response.gateway_request_ids.length ? "Gateway traces" : "No gateway request"}
            </summary>
            <Json data={{
              gateway_request_ids: response.gateway_request_ids, tools: response.tools,
            }} />
          </details> : <small className="text-muted-foreground">No tool or gateway request used</small>}
        </div> : <p role="status">Checking platform data…</p>}
      </div>)}
    </div>
    {error && <p role="alert">{error}</p>}
    <form className="flex items-end gap-3" onSubmit={e => { e.preventDefault(); void send(draft); }}>
      <textarea ref={input} aria-label="Question" rows={2} className="flex-1 min-w-0" maxLength={1200} disabled={exhausted}
        placeholder="Ask about spend, providers or a request ID…" value={draft}
        onChange={e => write(e.target.value)} onKeyDown={e => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send(draft);
          }
        }} />
      <Button type="submit" disabled={busy || exhausted || !draft.trim()} aria-label="Send"><Send /></Button>
    </form>
    <small>Model requests use the Copilot team budget. Check figures against the tool result.</small>
  </section>;
}
