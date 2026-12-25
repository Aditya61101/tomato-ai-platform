import { useContext, useState } from "react";
import { Plus } from "lucide-react";
import {
  Api,
  useList,
  useRead,
  money,
  type Team,
  type Key,
  type Version,
  type Resource,
} from "./api";
import {
  Button,
  Form,
  Panel,
  Table,
  State,
  Editor,
  Json,
  CopyButton,
  Modal,
} from "./shared";
export function Teams({
  teams,
  team,
  choose,
}: {
  teams: Team[];
  team?: Team;
  choose: (v: string) => void;
}) {
  const [saved, notify] = useState(false);
  const [edit, set] = useState<"team" | "new" | Key>(),
    [secret, reveal] = useState("");
  const base = "/teams/" + team?.id;
  const keys = useRead<Key[]>(team ? base + "/keys" : "");
  return (
    <>
      <Panel
        title={team?.name || "Team directory"}
        action={
          <Button onClick={() => set("team")}>
            <Plus />
            New team
          </Button>
        }
      >
        {!team ? (
          <Table
            headers={["Name", "Policy", "INR limit", "Status", "Actions"]}
            rows={teams.map((t) => [
              t.name,
              t.default_routing_policy,
              money(t.budget_inr),
              t.active ? "Active" : "Paused",
              <Button variant="outline" onClick={() => choose(t.id)}>
                Manage
              </Button>,
            ])}
          />
        ) : (
          <Form
            key={team.updated_at}
            label="Save team settings"
            path={base}
            method="PATCH"
            done={() => notify(true)}
            build={(d) => {
              const n = Number(d.tokens);
              if (d.tokens && (!Number.isSafeInteger(n) || n < 0))
                throw Error("Enter a valid whole token limit.");
              return {
                default_routing_policy: d.policy,
                budget_inr: d.inr || null,
                budget_tokens: d.tokens ? n : null,
                blocked_topics: d.topics
                  .split(",")
                  .map((x) => x.trim())
                  .filter(Boolean),
              };
            }}
          >
            <div className="grid sm:grid-cols-3 gap-4">
              <label>
                Routing policy
                <select
                  name="policy"
                  defaultValue={team.default_routing_policy}
                >
                  <option value="cheapest">Cheapest</option>
                  <option value="fastest">Fastest</option>
                  <option value="best_quality">Best quality</option>
                </select>
              </label>
              <label>
                INR limit
                <input
                  name="inr"
                  placeholder="Unlimited"
                  defaultValue={team.budget_inr ?? ""}
                />
              </label>
              <label>
                Token limit
                <input
                  name="tokens"
                  placeholder="Unlimited"
                  defaultValue={team.budget_tokens ?? ""}
                />
              </label>
            </div>
            <label>
              Blocked topics, comma separated
              <input
                name="topics"
                defaultValue={team.blocked_topics.join(", ")}
              />
            </label>
            <small>Clearing a limit removes that budget.</small>
            {saved && <p role="status">Team settings saved.</p>}
          </Form>
        )}
      </Panel>
      {team && (
        <Panel
          title="API keys"
          action={
            <Button onClick={() => set("new")}>
              <Plus />
              Issue key
            </Button>
          }
        >
          <State q={keys} />
          {keys.data && (
            <Table
              headers={["Key", "Prefix", "RPM", "Status", "Actions"]}
              rows={keys.data.map((k) => [
                k.name,
                k.prefix,
                k.rpm,
                k.active ? "Enabled" : "Disabled",
                <Button variant="outline" onClick={() => set(k)}>
                  Edit
                </Button>,
              ])}
            />
          )}
        </Panel>
      )}
      {edit && (
        <Modal
          title={
            edit === "team"
              ? "Create team"
              : edit === "new"
                ? "Issue API key"
                : "Edit key"
          }
          close={() => set(undefined)}
        >
          {edit === "team" ? (
            <Form
              label="Create team"
              path="/teams"
              build={(d) => d}
              done={() => set(undefined)}
            >
              <label>
                Name
                <input required name="name" />
              </label>
            </Form>
          ) : (
            <Form
              label="Save key"
              path={base + "/keys" + (edit === "new" ? "" : "/" + edit.id)}
              method={edit === "new" ? "POST" : "PATCH"}
              build={(d) => ({
                rpm: Number(d.rpm),
                ...(edit === "new"
                  ? { name: d.name }
                  : { active: d.active === "true" }),
              })}
              done={(r) => {
                set(undefined);
                if (r.api_key) reveal(r.api_key);
              }}
            >
              {edit === "new" ? (
                <label>
                  Name
                  <input required name="name" />
                </label>
              ) : (
                <label>
                  Status
                  <select name="active" defaultValue={String(edit.active)}>
                    <option value="true">Enabled</option>
                    <option value="false">Disabled</option>
                  </select>
                </label>
              )}
              <label>
                Requests per minute
                <input
                  required
                  type="number"
                  min="1"
                  name="rpm"
                  defaultValue={edit === "new" ? 60 : edit.rpm}
                />
              </label>
            </Form>
          )}
        </Modal>
      )}
      {secret && (
        <Modal title="Save your key now" close={() => reveal("")}>
          <p>This is the only time the full key is displayed.</p>
          <pre>{secret}</pre>
          <CopyButton text={secret} label="Copy API key" />
        </Modal>
      )}
    </>
  );
}
function Cases({ path }: { path: string }) {
  const [open, show] = useState(false);
  const q = useList<unknown>(open ? path : "");
  return (
    <div className="my-3">
      <Button variant="outline" onClick={() => show(!open)}>
        {open ? "Hide cases" : "View labelled cases"}
      </Button>
      {open && <State q={q} />}
      {open && q.data && <Json data={q.data} />}
    </div>
  );
}

export function Registry({
  base,
  kind,
}: {
  base: string;
  kind: "prompts" | "datasets";
}) {
  const { demo } = useContext(Api);
  const path = base + "/" + kind,
    prompt = kind === "prompts",
    noun = prompt ? "prompt" : "dataset";
  const items = useList<Resource>(path);
  const [create, start] = useState(false),
    [selected, select] = useState<Resource>();
  const item = items.data?.find((r) => r.id === selected?.id) ?? selected;
  const target = path + "/" + item?.id;
  const versions = target + (prompt ? "/versions" : "/snapshots");
  const q = useList<Version>(item ? versions : "");
  return (
    <>
      <Panel
        title={prompt ? "Prompt registry" : "Labelled datasets"}
        action={!demo &&
          <Button onClick={() => start(true)}>
            <Plus />
            New {noun}
          </Button>
        }
      >
        <State q={items} />
        {items.data && (
          <Table
            headers={[
              "Name",
              "Identifier",
              ...(prompt ? ["Production"] : []),
              "Actions",
            ]}
            rows={items.data.map((r) => [
              r.name,
              r.identifier,
              ...(prompt
                ? [r.production_version ? "v" + r.production_version : "Unset"]
                : []),
              <Button variant="outline" onClick={() => select(r)}>
                {demo ? "View" : "Manage"}
              </Button>,
            ])}
          />
        )}
      </Panel>
      {create && (
        <Modal title={"New " + noun} close={() => start(false)}>
          <Form
            path={path}
            label="Create"
            build={(d) => d}
            done={() => start(false)}
          >
            <label>
              Name
              <input required name="name" />
            </label>
            <label>
              Identifier
              <input
                required
                name="identifier"
                placeholder="refund_classification"
              />
            </label>
          </Form>
        </Modal>
      )}
      {item && (
        <Modal title={item.name} close={() => select(undefined)}>
          <State q={q} />
          {q.data && (
            <>
              {q.data.map((v) => (
                <details key={v.id}>
                  <summary>
                    Version {v.version}{" "}
                    {prompt
                      ? v.version === item.production_version
                        ? "· Production"
                        : ""
                      : "· " + v.case_count + " cases"}
                  </summary>
                  <Json data={v} />
                  {!prompt && <Cases path={versions + "/" + v.version + "/cases"} />}
                  {!demo && prompt && v.version !== item.production_version && (
                    <Form
                      path={target + "/promote"}
                      label={"Promote v" + v.version}
                      done={() => select(undefined)}
                      build={() =>
                        confirm("Change production to v" + v.version + "?")
                          ? {
                              version: v.version,
                              expected_current_version:
                                item.production_version ?? null,
                            }
                          : undefined
                      }
                    >
                      {null}
                    </Form>
                  )}
                </details>
              ))}
              {!demo && <><h2>New {prompt ? "version" : "snapshot"}</h2>
              <Form
                path={versions}
                label="Publish immutable revision"
                build={(d) => JSON.parse(d.json)}
                done={() => select(undefined)}
              >
                <Editor
                  initial={
                    prompt
                      ? {
                          messages: q.data[0]?.messages ?? [
                            { role: "user", content: "{{question}}" },
                          ],
                          variables: q.data[0]?.variables ?? [
                            { name: "question", type: "string" },
                          ],
                        }
                      : {
                          cases: [
                            {
                              identifier: "sample",
                              variables: { question: "Example" },
                              expected: "Answer",
                              evaluator_type: "exact_match",
                            },
                          ],
                        }
                  }
                />
              </Form></>}
            </>
          )}
        </Modal>
      )}
    </>
  );
}
