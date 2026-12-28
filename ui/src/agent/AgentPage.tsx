import { useSearchParams } from "react-router-dom";
import { SegmentedControl } from "../components/form";
import { AgentSettings } from "./AgentSettings";
import { AgentTalk } from "./AgentTalk";
import "../watches/ready.css";
import "./agent.css";

type View = "talk" | "settings";

export function AgentPage() {
  const [params, setParams] = useSearchParams();
  const view: View = params.get("view") === "settings" ? "settings" : "talk";
  return (
    <div className={`agentpage agentpage--${view}`}>
      <header className="agentpage__head">
        <h1>Agent</h1>
        <SegmentedControl
          aria-label="Agent"
          value={view}
          onChange={(next: View) => setParams(next === "settings" ? { view: next } : {})}
          options={[{ value: "talk", label: "Talk" }, { value: "settings", label: "Settings" }]}
        />
      </header>
      {view === "settings" ? <div className="agentpage__settings"><AgentSettings /></div> : <AgentTalk />}
    </div>
  );
}
