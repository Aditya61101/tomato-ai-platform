import { useContext, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  Api,
  useList,
  useRead,
  pct,
  ms,
  money,
  type Run,
  type Key,
  type Resource,
  type Version,
  type Group,
  type Cell,
} from "./api";
import { Form, Button, Modal, Json, Panel, State, Table } from "./shared";
import { TraceDetail } from "./Overview";

function Launch({ base, close }: { base: string; close: () => void }) {
  const [dataset, set] = useState("");
  const keys = useRead<Key[]>(base + "/keys"),
    prompts = useList<Resource>(base + "/prompts"),
    sets = useList<Resource>(base + "/datasets");
  const snapshots = useList<Version>(
    dataset ? base + "/datasets/" + dataset + "/snapshots" : "",
  );
  const ready = useRead<{ models: Record<string, unknown> }>(
    "/evaluations/ready",
  );
  return (
    <Modal title="New comparison" close={close}>
      {[keys, prompts, sets, ready].map((q, i) => (
        <State key={i} q={q} />
      ))}
      {ready.data && keys.data && prompts.data && sets.data && (
        <Form
          label="Review paid run"
          path={base + "/evaluations"}
          idempotent
          done={close}
          build={(d) => {
            const versions = d.versions.split(",").map(Number),
              models = d.models.split(",").map((v) => v.trim());
            const count =
              versions.length *
              models.length *
              (snapshots.data?.find((s) => s.id === d.snapshot_id)
                ?.case_count ?? 0);
            if (!count) throw Error("Choose a nonempty snapshot.");
            if (
              confirm(
                "Submit " +
                  count +
                  " paid evaluations before retries? Team budgets apply.",
              )
            )
              return {
                key_id: d.key_id,
                prompt_id: d.prompt_id,
                snapshot_id: d.snapshot_id,
                versions,
                models,
              };
          }}
        >
          <label>
            Team key
            <select required name="key_id">
              <option value="">Select active key</option>
              {keys.data
                .filter(
                  (k) =>
                    k.active &&
                    (!k.expires_at || Date.parse(k.expires_at) > Date.now()),
                )
                .map((k) => (
                  <option key={k.id} value={k.id}>
                    {k.name}
                  </option>
                ))}
            </select>
          </label>
          <label>
            Prompt
            <select required name="prompt_id">
              {prompts.data.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Versions
            <input name="versions" required defaultValue="1,2" />
          </label>
          <label>
            Dataset
            <select
              required
              value={dataset}
              onChange={(e) => set(e.target.value)}
            >
              <option value="">Select dataset</option>
              {sets.data.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </select>
          </label>
          {dataset && <State q={snapshots} />}
          <label>
            Snapshot
            <select required name="snapshot_id">
              {snapshots.data?.map((v) => (
                <option key={v.id} value={v.id}>
                  v{v.version} · {v.case_count} cases
                </option>
              ))}
            </select>
          </label>
          <label>
            Model aliases
            <input
              name="models"
              required
              defaultValue={Object.keys(ready.data.models)
                .slice(0, 2)
                .join(",")}
            />
          </label>
        </Form>
      )}
    </Modal>
  );
}
function Results({
  base,
  run,
  close,
}: {
  base: string;
  run: Run;
  close: () => void;
}) {
  const cache = useQueryClient(),
    [trace, show] = useState("");
  const path = base + "/evaluations/" + run.id;
  const { demo } = useContext(Api);
  const running = ["queued", "running", "cancelling"].includes(run.status);
  const groups = useRead<Group[]>(path + "/comparison", running);
  const cells = useList<Cell>(path + "/results", running);
  return (
    <Modal title={"Comparison · " + run.status} close={close}>
      <div className="flex flex-wrap gap-3">
        <Button variant="outline" onClick={() => cache.invalidateQueries()}>
          Refresh results
        </Button>
        {!demo && running && run.status !== "cancelling" && (
          <Form
            path={path + "/cancel"}
            label="Cancel run"
            build={() => (confirm("Cancel pending work?") ? {} : undefined)}
            done={close}
          >
            {null}
          </Form>
        )}
      </div>
      <State q={groups} />
      {groups.data && (
        <Table
          headers={["Prompt", "Model", "Correct", "Accuracy", "P95", "Spend"]}
          rows={groups.data.map((g) => [
            "v" + g.prompt_version,
            g.model,
            g.correct + "/" + g.expected,
            pct(g.end_to_end_accuracy),
            ms(g.p95_latency_ms),
            money(g.confirmed_inr),
          ])}
        />
      )}
      <details>
        <summary>Configuration and accounting</summary>
        <Json data={{ run, groups: groups.data }} />
      </details>
      <State q={cells} />
      {cells.data && (
        <Table
          headers={["Case", "Version", "Model", "Result", "Trace"]}
          rows={cells.data.map((c) => [
            c.case_identifier,
            c.prompt_version,
            c.model,
            c.failure ||
              c.score_reason ||
              (c.correct == null
                ? c.status
                : c.correct
                  ? "Matched"
                  : "Incorrect"),
            <Button
              variant="outline"
              size="sm"
              onClick={() => show(c.request_id)}
            >
              Inspect
            </Button>,
          ])}
        />
      )}
      {trace && (
        <TraceDetail request={trace} id={run.team_id} close={() => show("")} />
      )}
    </Modal>
  );
}
export function Evaluations({ base }: { base: string }) {
  const { demo } = useContext(Api);
  const q = useList<Run>(base + "/evaluations", true);
  const [selected, set] = useState("");
  const run = q.data?.find((r) => r.id === selected);
  return (
    <Panel
      title="Evaluation runs"
      action={!demo && <Button onClick={() => set("new")}>New comparison</Button>}
    >
      <State q={q} />
      {q.data && (
        <Table
          headers={["Created", "Versions", "Models", "Status", "Results"]}
          rows={q.data.map((r) => [
            new Date(r.created_at).toLocaleString(),
            r.spec.versions.join(", "),
            r.spec.models.join(", "),
            r.status,
            <Button variant="outline" onClick={() => set(r.id)}>
              Compare
            </Button>,
          ])}
        />
      )}
      {selected === "new" && <Launch base={base} close={() => set("")} />}
      {run && (
        <Results key={run.status} run={run} base={base} close={() => set("")} />
      )}
    </Panel>
  );
}
