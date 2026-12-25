import { useContext, useState } from "react";
import {
  Activity,
  Timer,
  IndianRupee,
  TriangleAlert,
  Layers,
  ArrowRight,
} from "lucide-react";
import {
  Api,
  useRead,
  ms,
  pct,
  money,
  provider,
  type Trace,
  type Page,
  type Team,
  type Metrics,
} from "./api";
import { Button, CopyButton, Json, Modal, Panel, State, Table } from "./shared";
type Props = { teams: Team[]; id: string };
export function TraceDetail({
  request,
  id,
  close,
}: {
  request: string;
  id: string;
  close: () => void;
}) {
  const q = useRead<Trace>("/traces/" + request + (id ? "?team_id=" + id : ""));
  return (
    <Modal title="Request details" close={close}>
      <State q={q} />
      {q.data && <><CopyButton text={request} label="Copy request ID" /><Json data={q.data} /></>}
    </Modal>
  );
}
export function Traces({ id, teams, more }: Props & { more?: () => void }) {
  const { demo } = useContext(Api);
  const [offset, set] = useState(0),
    [detail, inspect] = useState<Trace>();
  const q = useRead<Page<Trace>>(
    "/traces?limit=" +
      (more ? 5 : 25) +
      "&offset=" +
      offset +
      (id ? "&team_id=" + id : ""),
  );
  return (
    <Panel
      title={more ? "Recent requests" : "Request log"}
      action={
        more ? (
          <Button variant="ghost" onClick={more}>
            All traces <ArrowRight />
          </Button>
        ) : (
          <small>{demo ? "Last 30 days" : "Last 24 hours"} · local time</small>
        )
      }
    >
      <State q={q} />
      {q.data && (
        <Table
          headers={[
            "Time",
            "Team",
            "Provider",
            "Status",
            "Latency",
            "Cache",
            "Request",
          ]}
          rows={q.data.items.map((t) => [
            new Date(t.occurred_at).toLocaleTimeString(),
            teams.find((x) => x.id === t.team_id)?.name || t.team_id,
            provider(t.provider),
            <span
              className={t.error_code || t.http_status >= 400 ? "bad" : "good"}
            >
              {t.error_code || t.http_status}
            </span>,
            ms(t.latency_ms),
            t.cache_hit ? "Hit" : "—",
            <Button variant="outline" size="sm" onClick={() => inspect(t)}>
              Inspect
            </Button>,
          ])}
        />
      )}
      {!more && (
        <div className="flex gap-2 mt-4 justify-end">
          <Button
            variant="outline"
            disabled={!offset}
            onClick={() => set(offset - 25)}
          >
            Previous
          </Button>
          <Button
            variant="outline"
            disabled={q.data?.next_offset == null}
            onClick={() => set(q.data!.next_offset!)}
          >
            Next
          </Button>
        </div>
      )}
      {detail && (
        <TraceDetail
          request={detail.request_id}
          id={detail.team_id}
          close={() => inspect(undefined)}
        />
      )}
    </Panel>
  );
}
export function Overview({ teams, id, more }: { more: () => void } & Props) {
  const [offset, set] = useState(0);
  const q = useRead<Metrics>(
    "/metrics?limit=100&offset=" + offset + (id ? "&team_id=" + id : ""),
  );
  const m = q.data;
  if (!m) return <State q={q} />;
  const stats = [
    {
      title: "Requests",
      value: m.requests.toLocaleString(),
      icon: Activity,
      note: m.fallbacks + " fallbacks",
    },
    {
      title: "Confirmed spend",
      value: money(m.confirmed_inr),
      icon: IndianRupee,
      note: m.unconfirmed_attempts + " unconfirmed",
    },
    {
      title: "P95 latency",
      value: ms(m.p95_ms),
      icon: Timer,
      note: "P50 · " + ms(m.p50_ms),
    },
    {
      title: "Error rate",
      value: pct(m.error_rate),
      icon: TriangleAlert,
      note: m.errors + " errors",
    },
    {
      title: "Cache hit rate",
      value: pct(m.cache_hit_rate),
      icon: Layers,
      note: m.hits + " cache hits",
    },
  ];
  const rows = [...m.teams].sort(
    (a, b) => Number(b.confirmed_inr) - Number(a.confirmed_inr),
  );
  const total = m.providers.reduce((a, b) => a + b.accounting_attempts, 0);
  let start = 0;
  const colors = ["#f56548", "#214e48", "#e5ae43", "#8390cf", "#92c9ac"];
  const gradient = m.providers
    .map((p, i) => {
      const end = start + (100 * p.accounting_attempts) / (total || 1);
      const seg = colors[i % 5] + " " + start + "% " + end + "%";
      start = end;
      return seg;
    })
    .join(",");
  return (
    <>
      <State q={q} />
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
        {stats.map((s) => (
          <section key={s.title} className="panel stat">
            <div className="flex justify-between items-center text-sm gap-1">
              {s.title}
              <s.icon size={17} />
            </div>
            <strong>{s.value}</strong>
            <small>{s.note}</small>
          </section>
        ))}
      </div>
      <div className="grid gap-5 lg:grid-cols-[1.35fr_1fr]">
        <Panel title="Spend by team" action={<small>Confirmed · INR</small>}>
          <div className="max-h-72 overflow-auto pr-1">
            {rows.length === 0 && <p className="empty">No spend recorded.</p>}
            {rows.map((t) => (
              <div key={t.team_id} className="mb-4">
                <div className="flex justify-between gap-2 mb-2 font-medium">
                  <span className="truncate">
                    {teams.find((x) => x.id === t.team_id)?.name || t.team_id}
                  </span>
                  {money(t.confirmed_inr)}
                </div>
                <div className="h-2 rounded-full bg-stone-100">
                  <div
                    className="bg-primary h-full rounded-full"
                    style={{
                      width:
                        (100 * Number(t.confirmed_inr)) /
                          (Number(rows[0].confirmed_inr) || 1) +
                        "%",
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
          {(offset > 0 || m.next_offset != null) && (
            <div className="flex gap-2">
              <Button disabled={!offset} onClick={() => set(offset - 100)}>
                Previous
              </Button>
              <Button
                disabled={m.next_offset == null}
                onClick={() => set(m.next_offset!)}
              >
                Next
              </Button>
            </div>
          )}
        </Panel>
        <Panel title="Provider mix" action={<small>By attempt</small>}>
          <div className="flex gap-6 items-center justify-around flex-wrap py-4">
            <div
              className="ringchart"
              style={{
                background: total
                  ? "conic-gradient(" + gradient + ")"
                  : "#ebece8",
              }}
            >
              <div>
                <b>{total}</b>
                <small>Attempts</small>
              </div>
            </div>
            <div className="grow grid gap-4">
              {m.providers.map((p, i) => (
                <div key={p.provider}>
                  <div className="flex gap-2 items-center">
                    <i
                      className="rounded-full size-2.5"
                      style={{ background: colors[i % 5] }}
                    />
                    {provider(p.provider)}
                    <b className="ml-auto">
                      {pct(total ? p.accounting_attempts / total : null)}
                    </b>
                  </div>
                  <small className="ml-4">{money(p.confirmed_inr)}</small>
                </div>
              ))}
            </div>
          </div>
        </Panel>
      </div>
      <Traces teams={teams} id={id} more={more} />
    </>
  );
}
