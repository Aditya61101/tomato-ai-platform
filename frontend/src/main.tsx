import { Copilot } from "./Copilot";
import { Explorer } from "./Explorer";
import { Refund } from "./Refund";
import { Headset } from "lucide-react";
import { useContext, useEffect, useState } from "react";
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
import {
  Dialog, DialogClose, DialogContent, DialogTitle, DialogTrigger,
} from "./components/ui/dialog";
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
const sidebarClass = "h-dvh w-56 flex-col overflow-y-auto bg-[#102f2b] px-5 py-7 text-white";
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
function Navigation({ tab, demo, navigate, close, logout }: {
  tab: number;
  demo: boolean;
  navigate: (index: number) => void;
  close?: () => void;
  logout: () => void;
}) {
  return (
    <>
      <Logo />
      <nav aria-label="Console">
        {views.map(([name, Icon], i) => (
          <div key={name}>
            {(i === 0 || i === 2 || i === 3) && (
              <div className="category">
                {i === 0 ? "Monitor" : i === 2 ? "Access" : "Development"}
              </div>
            )}
            <button aria-current={tab === i ? "page" : undefined} onClick={() => navigate(i)}>
              <Icon size={18} />
              {demo && i === 2 ? "Teams" : name}
            </button>
          </div>
        ))}
        <a
          href="/refund"
          target="_blank"
          rel="noopener noreferrer"
          onClick={close}
          className="flex items-center gap-3 p-3 rounded-lg hover:bg-white/10"
        >
          <Headset size={18} />
          Refund agent ↗
        </a>
      </nav>
      <div className="mt-auto flex gap-3 items-center border-t border-white/15 pt-5">
        <ShieldCheck size={22} />
        {demo ? "Demo viewer" : "Administrator"}
        <button aria-label="Sign out" className="ml-auto" onClick={logout}>
          <LogOut size={18} />
        </button>
      </div>
    </>
  );
}
function Console({ logout }: { logout: () => void }) {
  const { demo } = useContext(Api);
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
  useEffect(() => {
    const desktop = window.matchMedia("(min-width: 64rem)");
    const closeOnDesktop = () => {
      if (desktop.matches) toggle(false);
    };
    desktop.addEventListener("change", closeOnDesktop);
    return () => desktop.removeEventListener("change", closeOnDesktop);
  }, []);
  const navigation = {
    tab, demo, logout,
    navigate: (index: number) => {
      go(index);
      toggle(false);
    },
  };
  return (
    <div className="layout">
      <aside className={`${sidebarClass} sticky top-0 z-20 hidden lg:flex`}>
        <Navigation {...navigation} />
      </aside>
      <div className="min-w-0">
        <header>
          <Dialog open={open} onOpenChange={toggle}>
            <DialogTrigger asChild>
              <Button variant="ghost" size="icon" className="lg:hidden" aria-label="Menu">
                <Menu />
              </Button>
            </DialogTrigger>
            <DialogContent
              className={`${sidebarClass} top-0 left-0 flex max-w-full translate-x-0 translate-y-0 gap-0 rounded-none border-0 sm:max-w-full`}
              showCloseButton={false}
              aria-describedby={undefined}
            >
              <DialogTitle className="sr-only">Navigation</DialogTitle>
              <DialogClose asChild>
                <Button variant="ghost" size="icon" className="absolute top-7 right-3" aria-label="Close navigation">
                  <X />
                </Button>
              </DialogClose>
              <Navigation {...navigation} close={() => toggle(false)} />
            </DialogContent>
          </Dialog>
          <span className="hidden sm:block min-w-0">
            AI gateway <span className="mx-2 text-stone-300">/</span>{" "}
            <b>{demo && tab === 2 ? "Teams" : views[tab][0]}</b>
          </span>

          <div className="ml-auto flex min-w-0 items-center gap-3">
            {tab < 6 && (
              <select aria-label="Team scope" value={id} onChange={(e) => set(e.target.value)}>
                <option value="">{demo ? "All demo teams" : "All teams"}</option>
                {teams.map((t) => (
                  <option value={t.id} key={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            )}
            <Button
              size="icon"
              variant="outline"
              aria-label="Refresh"
              onClick={() => cache.invalidateQueries()}
            >
              <RefreshCw className={busy ? "animate-spin" : ""} />
            </Button>
          </div>
        </header>
        <main key={tab + ":" + id}>
          <div className="flex items-center gap-3 justify-between flex-wrap">
            <h1>{demo && tab === 2 ? "Teams" : views[tab][0]}</h1>
            {tab < 2 && (
              <span className="flex items-center gap-2 text-sm text-muted-foreground">
                <CalendarDays size={16} />
                {demo ? "Last 30 days" : "Last 24 hours"}
              </span>
            )}
          </div>
          {demo && <div className="rounded-xl bg-emerald-50 p-3 text-sm text-emerald-950 [overflow-wrap:anywhere]">
            Read-only demo · {tab < 6 && team ? team.name : "All demo teams"} · 30-minute session · 20 Copilot questions
          </div>}
          <State q={q} />
          {q.data &&
            (tab === 0 ? (
              <Overview teams={teams} id={id} more={() => go(1)} />
            ) : tab === 1 ? (
              <Traces id={id} teams={teams} />
            ) : tab === 2 && demo ? (
              <div className="grid gap-4 md:grid-cols-2">
                {(team ? [team] : teams).map(t => (
                  <section key={t.id} className="panel grid gap-3">
                    <h2>{t.name}</h2>
                    <p>Routing policy · {t.default_routing_policy}</p>
                    <p>Monthly budget · {t.budget_inr == null ? "Unlimited" : "₹" + Number(t.budget_inr)} · {t.budget_tokens ?? "Unlimited"} tokens</p>
                    <Button variant="outline" onClick={() => { set(t.id); go(0); }}>
                      View overview
                    </Button>
                  </section>
                ))}
              </div>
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
                  {demo ? "View demo teams" : "Manage teams"}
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
    expires?: number;
  }>();
  const [busy, set] = useState(false),
    [error, fail] = useState("");
  useEffect(() => {
    if (!session?.expires) return;
    const timer = window.setTimeout(() => {
      session.cache.clear();
      login(undefined);
      fail("Demo session expired. Start a new session to continue.");
    }, Math.max(0, session.expires - Date.now()));
    return () => window.clearTimeout(timer);
  }, [session]);

  async function visit() {
    set(true);
    fail("");
    try {
      const res = await fetch("/admin/mcp/demo/session", {
        method: "POST", redirect: "error", cache: "no-store",
        signal: AbortSignal.timeout(10000),
      });
      if (res.status === 429) {
        fail("Too many demo sessions. Try again in a minute.");
        return;
      }
      if (!res.ok) throw Error();
      const {token, expires_in} = await res.json();
      const api = client(token, true);
      const expires = Date.now() + expires_in * 1000;
      const teams = await api.request<Team[]>("/teams");
      if (!teams.length) throw Error();
      const cache = new QueryClient({defaultOptions: {queries: {
        retry: false, refetchOnWindowFocus: false, staleTime: 10000,
      }}});
      cache.setQueryData(["/teams"], teams);
      login({api, cache, expires});
    } catch {
      fail("The demo is currently unavailable. Please try again later.");
    } finally {
      set(false);
    }
  }
  if (session)
    return (
      <QueryClientProvider client={session.cache}>
        <Api.Provider value={session.api}>
          <Console
            logout={() => {
              if (session.api.demo) void session.api.request("/session", "DELETE").catch(() => {});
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
          <Button type="button" disabled={busy} size="lg" onClick={visit}>
            Explore live demo <ArrowRight />
          </Button>
          <small>Read-only access to published demo teams. No token required.</small>
          <hr />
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
          <Button disabled={busy} variant="outline" size="lg">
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
