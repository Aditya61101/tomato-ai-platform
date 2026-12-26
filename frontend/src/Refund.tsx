import { useEffect, useRef, useState } from "react";
import {
  Headset,
  LoaderCircle,
  RefreshCw,
  Send,
  ShoppingBag,
} from "lucide-react";
import { Button, CopyButton, useConversationScroll } from "./shared";

type Order = {
  order_id: string;
  delivered_at: string;
  item: string;
  amount_paise: number;
  state: string;
  eligibility: string;
  expires_at: string | null;
  reference: string | null;
};
type Turn = {
  conversation_id: string;
  message: string;
  order: Order;
};
type Entry = { id: number; question: string } & (
  | { status: "pending" }
  | { status: "answered"; reply: Turn }
  | { status: "failed"; error: string }
);
type Thread = { entries: Entry[]; conversationId?: string };
const money = (o: Order) =>
  (o.amount_paise / 100).toLocaleString("en-IN", {
    style: "currency",
    currency: "INR",
  });
const errors: Record<number, string> = {
  401: "Session expired. Switch customer to start again.",
  404: "Order or conversation unavailable. Reconnect the customer.",
  409: "The order changed or is busy. Refresh orders before continuing.",
  410: "Conversation expired. Start a new conversation.",
  429: "Request limit reached. Wait before trying again.",
  422: "Check the message and selected order.",
};

type Session = { token: string; expires_at: string; name: string };
export function Refund() {
  const [session, set] = useState<Session>();
  const [busy, wait] = useState("");
  const [error, fail] = useState("");
  useEffect(() => {
    if (!session) return;
    const timer = setTimeout(
      () => {
        set(undefined);
        fail("Session expired. Choose a customer to start again.");
      },
      Date.parse(session.expires_at) - Date.now(),
    );
    return () => clearTimeout(timer);
  }, [session]);
  async function start(name: string) {
    wait(name);
    fail("");
    try {
      const res = await fetch("/refund/demo/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ persona: name.toLowerCase() }),
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(15000),
      });
      if (!res.ok) {
        fail(
          res.status === 429
            ? "All demo sessions are in use. Try again later."
            : "Demo unavailable. Check that the refund service has demo sessions enabled.",
        );
        return;
      }
      const data = await res.json();
      if (!data.token || !Number.isFinite(Date.parse(data.expires_at)))
        throw Error();
      set({ ...data, name });
    } catch {
      fail("Could not start the demo. Please try again.");
    } finally {
      wait("");
    }
  }
  return (
    <div className="min-h-screen bg-[#faf7f1]">
      <div className="bg-white border-b">
        <div className="max-w-5xl mx-auto px-4 sm:px-5 py-4 flex flex-wrap items-center gap-x-3 gap-y-2">
          <span className="text-2xl font-black tracking-tight italic text-primary">
            Tomato
          </span>
          <span className="border-l pl-3 text-muted-foreground">
            Order help
          </span>
          {session && (
            <Button
              className="ml-auto"
              variant="outline"
              onClick={() => set(undefined)}
            >
              Switch customer
            </Button>
          )}
        </div>
      </div>
      {session ? (
        <div className="max-w-5xl mx-auto px-4 py-6">
          <h1 className="mb-4">{session.name}’s orders</h1>
          <Support token={session.token} />
        </div>
      ) : (
        <div className="max-w-lg mx-auto px-5 pt-[10vh]">
          <div className="rounded-3xl bg-teal-950 p-7 text-white">
            <Headset size={38} className="text-orange-300 mb-6" />
            <h1>Who needs help?</h1>
            <p className="mt-2 text-teal-100">
              Choose a customer for a private 30-minute demo. Each visit starts
              with fresh orders. No real payments are made.
            </p>
          </div>
          {["Asha", "Kabir"].map((name, i) => (
            <button
              key={name}
              className="mt-3 bg-white rounded-2xl border p-5 flex w-full gap-4 items-center text-left hover:border-orange-500"
              disabled={!!busy}
              onClick={() => start(name)}
            >
              <span className="rounded-full bg-orange-100 text-orange-900 font-bold p-3 w-11 text-center">
                {name[0]}
              </span>
              <span>
                <strong className="text-lg">{name}</strong>
                <span className="block text-muted-foreground">
                  {i
                    ? "1 order · Masala dosa"
                    : "4 orders · Paneer roll and more"}
                </span>
              </span>
              <span className="ml-auto text-primary text-xl">
                {busy === name ? "…" : "→"}
              </span>
            </button>
          ))}
          {error && (
            <p role="alert" className="mt-4 text-destructive">
              {error}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
function Support({ token }: { token: string }) {
  const [orders, setOrders] = useState<Order[]>([]);
  const [selected, select] = useState("");
  const [threads, update] = useState<Record<string, Thread>>({});
  const [draft, write] = useState("");
  const [busy, wait] = useState("");
  const [error, fail] = useState("");

  const [now, tick] = useState(Date.now);
  const active = useRef<AbortController | null>(null);
  const sequence = useRef(0);
  const composer = useRef<HTMLTextAreaElement>(null);
  const order = orders.find((o) => o.order_id === selected);
  const thread = threads[selected];
  const { log, followLatest, trackScroll } = useConversationScroll(thread);
  const entries = thread?.entries ?? [];
  const last = entries.at(-1);
  const expired = last?.status === "failed" && last.error === errors[410];
  const expiry = Date.parse(order?.expires_at ?? "");
  const pending = order?.state === "pending";
  useEffect(() => {
    void request("orders");
    return () => active.current?.abort();
  }, []);
  useEffect(() => {
    if (!pending) return;
    const timer = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [pending]);
  function choose(id: string) {
    followLatest();
    select(id);
    write("");
    fail("");
  }
  async function request(action: "orders" | "chat" | "confirm" | "decline") {
    const question = draft.trim();
    if (
      active.current ||
      (action === "chat" && (!order || !question || expired))
    )
      return;
    const controller = new AbortController();
    active.current = controller;
    const entryId = action === "chat" ? ++sequence.current : undefined;
    wait(action);
    fail("");
    if (entryId !== undefined) {
      followLatest();
      const entry: Entry = { id: entryId, question, status: "pending" };
      update((previous) => ({
        ...previous,
        [selected]: {
          ...previous[selected],
          entries: [...(previous[selected]?.entries ?? []), entry].slice(-30),
        },
      }));
      write("");
      composer.current?.focus();
    }
    function settle(result: { reply: Turn } | { error: string }) {
      if (entryId === undefined) {
        if ("error" in result) fail(result.error);
        return;
      }
      update((previous) => {
        const current = previous[selected];
        if (!current) return previous;
        const entry: Entry =
          "reply" in result
            ? { id: entryId, question, status: "answered", reply: result.reply }
            : { id: entryId, question, status: "failed", error: result.error };
        return {
          ...previous,
          [selected]: {
            conversationId:
              "reply" in result
                ? result.reply.conversation_id
                : current.conversationId,
            entries: current.entries.map((e) => (e.id === entryId ? entry : e)),
          },
        };
      });
    }
    const timer = setTimeout(
      () => controller.abort(),
      action === "chat" ? 105000 : 15000,
    );
    try {
      const body =
        action === "orders"
          ? undefined
          : action === "chat"
            ? {
                order_id: selected,
                message: question,
                conversation_id: thread?.conversationId,
              }
            : { order_id: selected, reference: order?.reference };
      const res = await fetch("/refund/" + action, {
        method: body ? "POST" : "GET",
        body: JSON.stringify(body),
        headers: {
          Authorization: "Bearer " + token.trim(),
          "Content-Type": "application/json",
        },
        signal: controller.signal,
        cache: "no-store",
        redirect: "error",
      });
      if (!res.ok) {
        settle({
          error:
            errors[res.status] ??
            "Refund service unavailable. Refresh orders to check the outcome.",
        });
        return;
      }
      const data = await res.json();
      tick(Date.now());
      if (action === "orders") {
        const rows: Order[] = data;
        if (!rows.length) {
          fail("No orders found for this customer.");
          return;
        }
        if (!rows.some((o) => o.order_id === selected))
          choose(rows[0].order_id);
        setOrders(rows);
      } else {
        const next: Order = action === "chat" ? data.order : data;
        if (next.order_id !== selected) throw Error();
        setOrders((previous) =>
          previous.map((o) => (o.order_id === selected ? next : o)),
        );
        if (action === "chat") {
          settle({ reply: data });
        }
      }
    } catch {
      settle({
        error:
          "Could not verify the response. Check the service and refresh orders before retrying.",
      });
    } finally {
      clearTimeout(timer);
      active.current = null;
      wait("");
    }
  }
  const alert = error && (
    <p role="alert" className="text-destructive">
      {error}
    </p>
  );
  if (!order)
    return (
      <div>
        {alert}
        {busy ? (
          "Loading orders…"
        ) : (
          <Button onClick={() => request("orders")}>Retry</Button>
        )}
      </div>
    );
  return (
    <div className="grid gap-4 lg:grid-cols-[285px_minmax(0,1fr)] items-start">
      <section className="panel grid gap-3">
        <div className="flex justify-between items-center">
          <h2>Your orders</h2>
          <Button
            variant="outline"
            size="icon"
            aria-label="Refresh orders"
            disabled={!!busy}
            onClick={() => request("orders")}
          >
            <RefreshCw size={16} />
          </Button>
        </div>
        <div className="flex overflow-x-auto gap-2 lg:grid">
          {orders.map((o) => (
            <button
              key={o.order_id}
              aria-pressed={selected === o.order_id}
            className="border rounded-xl p-3 text-left w-48 shrink-0 lg:w-full [overflow-wrap:anywhere] aria-pressed:bg-accent aria-pressed:border-teal-700"
              disabled={!!busy}
              onClick={() => choose(o.order_id)}
            >
              <span className="flex flex-wrap justify-between gap-1 text-xs text-muted-foreground">
                {o.order_id}
                <span className="capitalize">{o.state}</span>
              </span>
              <span className="block font-semibold mt-1">{o.item}</span>
              {money(o)}
            </button>
          ))}
        </div>
      </section>
      <section className="panel grid gap-4">
        <div className="flex items-center gap-3 flex-wrap">
          <ShoppingBag className="text-primary" />
          <div className="min-w-0">
            <h2>
              {order.item} · {selected}
            </h2>
            <p className="text-muted-foreground">
              {money(order)} · Delivered{" "}
              {new Date(order.delivered_at).toLocaleDateString()}
            </p>
          </div>
          <strong
            role="status"
            className="ml-auto rounded-full px-3 py-1 bg-accent capitalize"
          >
            {order.state}
          </strong>
        </div>
        <div
          ref={log}
          role="log"
          aria-label="Conversation"
          tabIndex={0}
          onScroll={trackScroll}
          className="border-y py-4 grid gap-5 max-h-[45dvh] overflow-y-auto overscroll-y-contain break-words"
        >
          {!entries.length && (
            <div className="py-6 text-center">
              <Headset className="mx-auto mb-3 text-teal-800" size={30} />
              <h2>How can I help with this order?</h2>
              <div className="flex flex-wrap gap-2 mt-4 justify-center">
                {["My item was missing", "Refund policy", "Refund status"].map(
                  (s) => (
                    <Button
                      key={s}
                      variant="outline"
                      disabled={!!busy}
                      onClick={() => {
                        write(s);
                        composer.current?.focus();
                      }}
                    >
                      {s}
                    </Button>
                  ),
                )}
              </div>
            </div>
          )}
          {entries.map((entry) => (
            <div
              key={entry.id}
              className="grid gap-3 min-w-0 [overflow-wrap:anywhere]"
            >
              <p className="justify-self-end bg-teal-950 text-white rounded-xl p-3 max-w-[85%] whitespace-pre-wrap">
                {entry.question}
              </p>
              {entry.status === "answered" ? (
                <p className="justify-self-start bg-accent rounded-xl p-3 whitespace-pre-wrap">
                  {entry.reply.message}
                </p>
              ) : entry.status === "pending" ? (
                <div
                  role="status"
                  className="justify-self-start flex items-center gap-2 rounded-xl bg-accent px-3 py-2 text-muted-foreground"
                >
                  <LoaderCircle
                    size={16}
                    className="shrink-0 motion-safe:animate-spin"
                    aria-hidden="true"
                  />
                  Checking the order…
                </div>
              ) : (
                <div className="justify-self-start rounded-xl border border-red-200 bg-red-50 p-3 grid gap-2">
                  <p role="alert" className="text-destructive">
                    {entry.error}
                  </p>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    className="justify-self-start"
                    disabled={!!busy || expired || !!draft}
                    onClick={() => {
                      write(entry.question);
                      composer.current?.focus();
                    }}
                  >
                    Edit message
                  </Button>
                </div>
              )}
            </div>
          ))}
        </div>
        {order.state === "refunded" && (
          <p role="status">Demo refund confirmed for {money(order)}.</p>
        )}
        {order.state === "escalated" && (
          <p>Sent for human review. Keep the reference below.</p>
        )}
        {order.state === "rejected" && (
          <p>This claim falls outside the 48-hour refund window.</p>
        )}
        {order.reference && (
          <div className="rounded-xl border p-3 grid gap-2">
            <div className="text-xs break-all flex flex-wrap items-center gap-2">Reference · {order.reference}<CopyButton text={order.reference} label="Copy reference" /></div>
            {pending &&
              (expiry > now ? (
                <>
                  <strong>
                    Refund {money(order)}? Offer expires at{" "}
                    {new Date(expiry).toLocaleTimeString()}.
                  </strong>
                  <div className="flex gap-2 flex-wrap">
                    <Button
                      disabled={!!busy}
                      onClick={() => request("confirm")}
                    >
                      Confirm refund
                    </Button>
                    <Button
                      disabled={!!busy}
                      variant="outline"
                      onClick={() => request("decline")}
                    >
                      Decline
                    </Button>
                  </div>
                </>
              ) : (
                <p>Offer expired. Refresh orders.</p>
              ))}
          </div>
        )}
        {alert}
        {expired && (
          <Button
            onClick={() => {
              update((previous) => ({
                ...previous,
                [selected]: { entries: [] },
              }));
              fail("");
            }}
          >
            Start new conversation
          </Button>
        )}
        <form
          className="flex items-end gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (draft.trim() && !busy && !expired) void request("chat");
          }}
        >
          <textarea
            ref={composer}
            aria-label="Message"
            placeholder="Ask about this order…"
            maxLength={1500}
            rows={1}
            className="min-h-11 max-h-40 resize-y font-sans text-sm"
            disabled={expired || (!!busy && busy !== "chat")}
            value={draft}
            onChange={(e) => write(e.target.value)}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing
              ) {
                e.preventDefault();
                if (!busy && !expired) e.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <Button
            type="submit"
            aria-label="Send"
            className="h-11"
            disabled={!!busy || expired || !draft.trim()}
          >
            <Send size={16} />
          </Button>
        </form>
      </section>
    </div>
  );
}
