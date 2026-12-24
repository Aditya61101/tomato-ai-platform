import { Copilot } from "./Copilot";
import { Explorer } from "./Explorer";
import { Refund } from "./Refund";
import { Headset } from "lucide-react";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
  useIsFetching,
} from "@tanstack/react-query";
import {
  LayoutDashboard,
  Activity,
  Users,
  FileText,
  Database,
  FlaskConical,
  Cable,
  Bot,
  LogOut,
  RefreshCw,
  ArrowRight,
  LockKeyhole,
  CalendarDays,
  Menu,
  X,
  ShieldCheck,
} from "lucide-react";
import { Api, client, useRead, type Team } from "./api";
import { Button, State } from "./shared";
import { Teams, Registry } from "./Manage";
import { Overview, Traces } from "./Overview";
import { Evaluations } from "./Evaluations";
import "@fontsource-variable/inter/index.css";
import "./style.css";
const views = [
  ["Overview", LayoutDashboard],
  ["Traces", Activity],
  ["Teams & keys", Users],
  ["Prompts", FileText],
  ["Datasets", Database],
  ["Evaluations", FlaskConical],
  ["MCP Explorer", Cable],
  ["Platform Copilot", Bot],
] as const;
function Logo() {
  return (
    <div className="flex gap-2 items-center font-bold tracking-tight text-2xl">
      <svg width="34" height="34" viewBox="0 0 40 40" aria-hidden="true">
        <path
          fill="#ff674b"
          d="M20 9C3 4-3 24 9 34Q20 41 31 34C43 24 37 4 20 9Z"
        />
        <path
          fill="#a9d585"
          d="M20 9Q17 1 11 1L14 8L5 11L16 13L14 18L21 13L31 17L26 11L34 7L23 8L25 1Z"
        />
        <path
          fill="none"
          stroke="#ffcdb8"
          strokeWidth="3"
          strokeLinecap="round"
          d="M9 18Q7 21 8 24"
        />
      </svg>
      Tomato
    </div>
  );
}
function Console({ logout }: { logout: () => void }) {
  const [tab, go] = useState(0),
    [scope, set] = useState(""),
    [open, toggle] = useState(false);
  const q = useRead<Team[]>("/teams"),
    cache = useQueryClient(),
    busy = useIsFetching();
  const teams = q.data ?? [],
    team = teams.find((t) => t.id === scope),
    id = team?.id ?? "",
    base = "/teams/" + id;
  return (
    <div className="layout">
      {open && (
        <button
          className="fixed inset-0 bg-black/40 z-10 lg:hidden"
          onClick={() => toggle(false)}
          aria-label="Close navigation"
        />
      )}
      <aside className={open ? "visibleNav" : ""}>
        <Logo />
        <button
          className="absolute top-8 right-4 lg:hidden"
          onClick={() => toggle(false)}
          aria-label="Close"
        >
          <X />
        </button>
        <nav>
          {views.map(([name, Icon], i) => (
            <div key={name}>
              {(i === 0 || i === 2 || i === 3) && (
                <div className="category">
                  {i === 0 ? "Monitor" : i === 2 ? "Access" : "Development"}
                </div>
              )}
              <button
                aria-current={tab === i ? "page" : undefined}
                onClick={() => {
                  go(i);
                  toggle(false);
                }}
              >
                <Icon size={18} />
                {name}
              </button>
            </div>
          ))}
          <a
            href="/refund"
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-3 p-3 rounded-lg hover:bg-white/10"
          >
            <Headset size={18} />
            Refund agent ↗
          </a>
        </nav>
        <div className="mt-auto flex gap-3 items-center border-t border-white/15 pt-5">
          <ShieldCheck size={22} />
          Administrator
          <button aria-label="Sign out" className="ml-auto" onClick={logout}>
            <LogOut size={18} />
          </button>
        </div>
      </aside>
      <div className="min-w-0">
        <header>
          <button
            className="lg:hidden"
            aria-label="Menu"
            onClick={() => toggle(true)}
          >
            <Menu />
          </button>
          <span className="hidden sm:block">
            AI gateway <span className="mx-2 text-stone-300">/</span>{" "}
            <b>{views[tab][0]}</b>
          </span>

          <select
            aria-label="Team scope"
            hidden={tab >= 6}
            className="ml-auto"
            value={id}
            onChange={(e) => set(e.target.value)}
          >
            <option value="">All teams</option>
            {teams.map((t) => (
              <option value={t.id} key={t.id}>
                {t.name}
              </option>
            ))}
          </select>
          <Button
            size="icon"
            variant="outline"
            aria-label="Refresh"
            onClick={() => cache.invalidateQueries()}
          >
            <RefreshCw className={busy ? "animate-spin" : ""} />
          </Button>
        </header>
        <main key={tab + ":" + id}>
          <div className="flex items-center gap-3 justify-between flex-wrap">
            <h1>{views[tab][0]}</h1>
            {tab < 2 && (
              <span className="flex items-center gap-2 text-sm text-muted-foreground">
                <CalendarDays size={16} />
                Last 24 hours
              </span>
            )}
          </div>
          <State q={q} />
          {q.data &&
            (tab === 0 ? (
              <Overview teams={teams} id={id} more={() => go(1)} />
            ) : tab === 1 ? (
              <Traces id={id} teams={teams} />
            ) : tab === 2 ? (
              <Teams teams={teams} team={team} choose={set} />
            ) : tab === 7 ? (
              <Copilot />
            ) : tab === 6 ? (
              <Explorer teams={teams} />
            ) : !id ? (
              <section className="panel">
                <h2>Select a team</h2>
                <p className="my-3">
                  Choose a team above to view {views[tab][0].toLowerCase()}.
                </p>
                <Button variant="outline" onClick={() => go(2)}>
                  Manage teams
                </Button>
              </section>
            ) : tab === 5 ? (
              <Evaluations base={base} />
            ) : (
              <Registry base={base} kind={tab === 3 ? "prompts" : "datasets"} />
            ))}
        </main>
      </div>
    </div>
  );
}
function App() {
  const [session, login] = useState<{
    api: ReturnType<typeof client>;
    cache: QueryClient;
  }>();
  const [busy, set] = useState(false),
    [error, fail] = useState("");
  if (session)
    return (
      <QueryClientProvider client={session.cache}>
        <Api.Provider value={session.api}>
          <Console
            logout={() => {
              session.cache.clear();
              login(undefined);
            }}
          />
        </Api.Provider>
      </QueryClientProvider>
    );
  return (
    <div className="login">
      <div className="max-w-sm w-full">
        <Logo />
        <form
          className="panel mt-7 grid gap-5"
          onSubmit={async (e) => {
            e.preventDefault();
            set(true);
            fail("");
            const api = client(
              String(new FormData(e.currentTarget).get("token")).trim(),
            );
            e.currentTarget.reset();
            try {
              const teams = await api.request<Team[]>("/teams");
              const cache = new QueryClient({
                defaultOptions: {
                  queries: {
                    retry: false,
                    refetchOnWindowFocus: false,
                    staleTime: 10000,
                  },
                },
              });
              cache.setQueryData(["/teams"], teams);
              login({ api, cache });
            } catch (e) {
              fail(e instanceof Error ? e.message : "Unable to connect");
            } finally {
              set(false);
            }
          }}
        >
          <h1>Gateway console</h1>
          <label>
            Administrator token
            <input
              name="token"
              type="password"
              autoComplete="off"
              required
              placeholder="Enter your token"
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <Button disabled={busy} size="lg">
            {busy ? "Connecting…" : "Sign in"}
            <ArrowRight />
          </Button>
          <small className="flex gap-2 items-center">
            <LockKeyhole size={14} />
            Your session ends when you reload.
          </small>
        </form>
      </div>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  /^\/refund\/?$/.test(location.pathname) ? <Refund /> : <App />,
);
