import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { serviceErrorMessage } from "@pheasant/ui/components/form";
import { EmptyTab } from "../EmptyTab";
import { historyApi } from "./api";
import { Channels } from "./Channels";
import { ConversationView } from "./ConversationView";
import { TABS, historyTab } from "./model";
import { PatternsView } from "./PatternsView";
import { ProductsView } from "./ProductsView";
import { Timeline } from "./Timeline";
import { Topics } from "./Topics";
import "./history.css";

export const PRODUCTS_KEY = ["ai-history", "products"];

export function HistoryTab() {
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const tab = historyTab(pathname);
  const products = useQuery({ queryKey: PRODUCTS_KEY, queryFn: historyApi.products, retry: false, refetchInterval: 30_000 });
  const conversation = params.get("open");
  const held = products.data;
  const empty = held !== undefined && held.products.every((product) => product.conversations === 0);
  return (
    <div className="aih">
      <div className="aih__bar">
        <nav className="aih__tabs" aria-label="AI history">
          {TABS.map((entry) => (
            <Link key={entry.id} to={entry.to} className="aih__tab" aria-current={tab === entry.id ? "page" : undefined}>
              {entry.label}
            </Link>
          ))}
        </nav>
        <span className="pill pill--accent">Private to you</span>
      </div>
      {products.isError ? <p className="error">{serviceErrorMessage(products.error, "AI history could not be loaded.")}</p> : null}
      {products.isLoading ? <p className="muted">Loading…</p> : null}
      {held && !held.available ? (
        <EmptyTab title="AI history needs your own sign-in">
          <p>It is private to one person, so it stays off until you sign in as yourself. A shared token cannot open it.</p>
        </EmptyTab>
      ) : null}
      {held?.available ? (
        conversation ? (
          <ConversationView id={conversation} turn={params.get("turn")} />
        ) : tab === "products" ? (
          <ProductsView held={held} forgetting={params.get("forget") === "1"} />
        ) : empty ? (
          <EmptyTab title={!held.products.some((product) => product.on) ? "Your AI history is off" : "Nothing has arrived yet"}>
            <p>
              Your conversations with Claude Code, Codex, ChatGPT and others, in one place only you can read. Each product
              stays off until you switch it on.
            </p>
            <p>
              <Link className="btn btn--primary" to="/ai-history/products">Choose products</Link>
            </p>
          </EmptyTab>
        ) : tab === "channels" ? (
          <Channels />
        ) : tab === "topics" ? (
          <Topics />
        ) : tab === "patterns" ? (
          <PatternsView />
        ) : (
          <Timeline />
        )
      ) : null}
    </div>
  );
}
