import { useContext, useState } from "react";
import { Play, Cable } from "lucide-react";
import { Api, useRead, money, pct, ms, type Team } from "./api";
import { Button, Json, CopyButton } from "./shared";

type Field = {
  type: string;
  enum?: string[];
  default?: number | string;
  minimum?: number;
  maximum?: number;
  pattern?: string;
};
type Tool = {
  name: string;
  description: string;
  inputSchema: { properties: Record<string, Field>; required?: string[] };
};
type Data = Record<string, unknown>;
const path = "/mcp/explorer";
const title = (s: string) => s.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());

function display(key: string, value: unknown) {
  if (value == null) return "—";
  if (key.endsWith("_inr")) return money(String(value));
  if (key.endsWith("_rate")) return pct(Number(value));
  if (key.endsWith("_ms")) return ms(Number(value));
  return String(value);
}

function Results({ data }: { data: Data }) {
  return <div className="grid gap-3">
    {Object.entries(data).map(([key, value]) => Array.isArray(value) ?
      <div key={key} className="grid gap-2">
        <strong>{title(key)}</strong>
        {!value.length && <small>No matching records.</small>}
        {value.map((row, i) => <div key={i} className="rounded-lg bg-stone-50 p-3">
          <Results data={row} />
        </div>)}
      </div> :
      <div key={key} className="flex flex-wrap justify-between gap-2 text-sm">
        <span className="text-muted-foreground">{title(key)}</span>
        <b className="break-all tabular-nums">{display(key, value)}</b>
      </div>)}
  </div>;
}

function Runner({ tool, teams }: { tool: Tool; teams: Team[] }) {
  const api = useContext(Api);
  const [busy, setBusy] = useState(false);
  const [failed, fail] = useState("");
  const [result, show] = useState<{ data: Data; elapsed: number }>();
  const fields = Object.entries(tool.inputSchema.properties).filter(([key]) => key !== "as_of");
  return <div className="min-w-0 grid gap-5 content-start">
    <form className="panel grid gap-4" onChange={() => { show(undefined); fail(""); }}
      onSubmit={async e => {
        e.preventDefault();
        if (busy) return;
        const form = new FormData(e.currentTarget);
        const args = Object.fromEntries(fields.map(([key, field]) =>
          [key, field.type === "integer" ? Number(form.get(key)) : form.get(key)]));
        setBusy(true);
        fail("");
        show(undefined);
        if (args.team_id === "") delete args.team_id;
        const start = performance.now();
        try {
          const data = await api.request<Data>(path, "POST", { name: tool.name, arguments: args });
          show({ data, elapsed: performance.now() - start });
        } catch (e) { fail(e instanceof Error ? e.message : "Could not run tool"); }
        finally { setBusy(false); }
      }}>
      <h2>{title(tool.name)}</h2>
      <p className="text-sm text-muted-foreground">{tool.description}</p>
      <fieldset disabled={busy} className="grid gap-4 sm:grid-cols-2 min-w-0">
        {fields.map(([key, f]) => <label key={key}>{title(key)}
          {key === "team_id" ? <select name={key} required={tool.inputSchema.required?.includes(key)} defaultValue="">
            <option disabled={tool.inputSchema.required?.includes(key)} value="">{tool.inputSchema.required?.includes(key) ? "Choose a team" : api.demo ? "All demo teams" : "All teams"}</option>
            {teams.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select> : f.enum ? <select name={key} defaultValue={f.default}>
            {f.enum.map(v => <option key={v} value={v}>{title(v)}</option>)}
          </select> : <input name={key} type={f.type === "integer" ? "number" : "text"}
            required={tool.inputSchema.required?.includes(key)} min={f.minimum} max={f.maximum}
            pattern={f.pattern} defaultValue={f.default} autoComplete="off" />}
        </label>)}
      </fieldset>
      <Button className="justify-self-start" disabled={busy}><Play />{busy ? "Running…" : "Run tool"}</Button>
      {failed && <p role="alert">{failed}</p>}
    </form>
    {result && <section className="panel grid gap-4 min-w-0">
      <div className="flex justify-between"><h2>Result</h2><small>{ms(result.elapsed)} round trip</small></div>
      <Results data={result.data} />
      <details className="min-w-0"><summary className="cursor-pointer">Raw JSON</summary>
        <Json data={result.data} />
      </details>
    </section>}
  </div>;
}

export function Explorer({ teams }: { teams: Team[] }) {
  const { demo } = useContext(Api);
  const q = useRead<Tool[]>(path);
  const [name, choose] = useState("rank_teams_by_spend");
  const tools = q.data ?? [];
  const selected = tools.find(t => t.name === name) ?? tools[0];
  return <>
    <div role="status" className="flex items-center gap-2 text-sm">
      <Cable size={17} />{q.isError ? "MCP unavailable. Refresh to retry." :
        q.isFetching ? "Discovering tools…" : "Connected · " + tools.length + " read-only tools · " + (demo ? "All demo teams" : "Platform-wide")}
    </div>
    {!q.isError && selected && <div className="grid gap-5 lg:grid-cols-[minmax(220px,1fr)_2fr] items-start">
      <section className="panel grid gap-2">
        <h2>Tools</h2>
        {tools.map(t => <button key={t.name} aria-pressed={selected.name === t.name}
          className="rounded-lg p-3 text-left text-sm hover:bg-stone-100 aria-pressed:bg-emerald-50 aria-pressed:text-emerald-900 aria-pressed:font-semibold"
          onClick={() => choose(t.name)}>{title(t.name)}</button>)}
      </section>
      <Runner key={selected.name} tool={selected} teams={teams} />
    </div>}
    {!demo && <details className="panel text-sm">
      <summary className="cursor-pointer font-semibold">Connect an external client</summary>
      <p className="my-3">Use Streamable HTTP with a dedicated operator MCP bearer token. Keep your admin token separate.</p>
      <code className="break-all">{location.origin}/mcp</code> <CopyButton text={location.origin + "/mcp"} label="Copy URL" />
    </details>}
  </>;
}
