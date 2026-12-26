import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { agents, type AgentPublication, type AskedAgent } from "../api/agents";
import type { SettingScope } from "../api/client";
import { knowledgeBases } from "../api/knowledgeBases";
import { AgentQuestions } from "../components/AgentQuestions";
import { CopyLine } from "../components/CopyLine";
import { Button, Select, TextInput } from "../components/form";
import { MODE_LABEL, agentName, cardPill, duration, publicationPill, taskState, weekLine } from "./agentsModel";

export function AgentsPanel({
  knowledgeBase,
  onChange,
}: {
  knowledgeBase: string | null;
  onChange: (id: string | null) => void;
}) {
  const scope = { knowledgeBase };
  const key = ["agents", knowledgeBase];
  const page = useQuery({ queryKey: key, queryFn: () => agents.page(scope), retry: false });
  const list = useQuery({ queryKey: ["knowledge-bases"], queryFn: knowledgeBases.list, retry: false, staleTime: 30_000 });
  const offered = (list.data?.knowledge_bases ?? []).filter((entry) => entry.lifecycle === "active");
  return (
    <>
      <div className="admin-scope">
        <label className="small">
          <span className="pill pill--accent admin-pill">Per knowledge base</span> Agents of{" "}
          <Select
            compact
            aria-label="Which knowledge base's agents to show"
            value={knowledgeBase ?? ""}
            onChange={(event) => onChange(event.target.value || null)}
          >
            {offered.map((entry) => (
              <option key={entry.id} value={entry.kind === "configured" ? "" : entry.id}>
                {entry.name}
              </option>
            ))}
          </Select>
        </label>
      </div>
      {page.isLoading ? <p className="muted small">Loading…</p> : null}
      {page.isError ? <div className="banner banner--error">{(page.error as Error).message}</div> : null}
      {page.data ? (
        <>
          <Published state={page.data.published} scope={scope} queryKey={key} />
          <Asked rows={page.data.agents} scope={scope} queryKey={key} />
          {page.data.questions.length ? (
            <section className="section controls-card" aria-labelledby="agent-questions-title">
              <h2 className="section__title" id="agent-questions-title">
                Waiting for you
              </h2>
              <AgentQuestions questions={page.data.questions} />
            </section>
          ) : null}
          {page.data.published.can_change ? <Tasks scope={scope} /> : null}
        </>
      ) : null}
    </>
  );
}

function Published({
  state,
  scope,
  queryKey,
}: {
  state: AgentPublication;
  scope: SettingScope;
  queryKey: unknown[];
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(state.name);
  const [description, setDescription] = useState(state.description);
  const refresh = () => queryClient.invalidateQueries({ queryKey });
  const publish = useMutation({
    mutationFn: () => agents.publish({ name, description }, scope),
    onSuccess: refresh,
  });
  const unpublish = useMutation({ mutationFn: () => agents.unpublish(scope), onSuccess: refresh });
  const failed = (publish.error ?? unpublish.error) as Error | null;
  const pill = publicationPill(state);
  const busy = publish.isPending || unpublish.isPending;
  return (
    <section className="section controls-card" aria-labelledby="agent-published-title" data-testid="agent-published">
      <div className="controls-card__head">
        <h2 className="section__title" id="agent-published-title">
          Published as an agent
        </h2>
        <span className={`pill ${pill.tone}`}>{pill.label}</span>
      </div>
      <p className="muted small">
        Other agents can ask this knowledge base questions over A2A and get cited answers. They read
        what is indexed here and nothing behind it.
      </p>
      {state.not_publishable ? (
        <div className="banner banner--info" role="note">
          {state.not_publishable}
        </div>
      ) : null}
      {failed ? <div className="banner banner--error">{failed.message}</div> : null}
      {state.published ? (
        <>
          <p className="small">Endpoint</p>
          <CopyLine command={state.endpoints.jsonrpc} />
          <p className="small">
            <strong>Who may call:</strong> {state.who_may_call}
            {state.card_is_public ? ". Anyone can read the card." : ". The card is shown only to them."}
          </p>
          <p className="small">
            <strong>Last 7 days:</strong> {weekLine(state.last_7_days)}
          </p>
          <p className="small">
            <strong>Skills on the card</strong>
            {state.signed ? " (signed)" : ""}
          </p>
          <ul className="small">
            {state.skills.map((skill) => (
              <li key={skill.id}>
                {skill.name}: <span className="muted">{skill.description}</span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {state.can_change && state.enabled && !state.not_publishable ? (
        <fieldset className="controls-card__form" disabled={busy}>
          <legend className="muted small">What the card says</legend>
          <label className="small">
            Name <TextInput value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
          </label>
          <label className="small">
            Description{" "}
            <TextInput
              value={description}
              placeholder="What this knowledge base answers"
              onChange={(event) => setDescription(event.target.value)}
            />
          </label>
          <div className="button-row">
            <Button variant="primary" onClick={() => publish.mutate()}>
              {state.published ? "Save the card" : "Publish"}
            </Button>
            {state.published ? <Button onClick={() => unpublish.mutate()}>Unpublish</Button> : null}
          </div>
        </fieldset>
      ) : null}
    </section>
  );
}

function Asked({ rows, scope, queryKey }: { rows: AskedAgent[]; scope: SettingScope; queryKey: unknown[] }) {
  const queryClient = useQueryClient();
  const [address, setAddress] = useState("");
  const [name, setName] = useState("");
  const [mode, setMode] = useState<AskedAgent["mode"]>("keep_cited");
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey });
    void queryClient.invalidateQueries({ queryKey: ["live-sources"] });
  };
  const add = useMutation({
    mutationFn: () => agents.add({ name: name || agentName(address), address: address.trim(), mode }, scope),
    onSuccess: () => {
      setAddress("");
      setName("");
      refresh();
    },
  });
  return (
    <section className="section controls-card" aria-labelledby="agent-asked-title" data-testid="agents-asked">
      <h2 className="section__title" id="agent-asked-title">
        Agents this knowledge base asks
      </h2>
      <p className="muted small">
        Each one is a live source: start a question with its @key to ask it alone. Its card is checked
        before anything it says about itself is used, and your question passes the content guard first.
      </p>
      {rows.map((row) => (
        <Agent key={row.name} row={row} scope={scope} onDone={refresh} />
      ))}
      {rows.length ? null : <p className="muted small">None yet.</p>}
      <form
        className="controls-card__form"
        onSubmit={(event) => {
          event.preventDefault();
          add.mutate();
        }}
      >
        <label className="small">
          Address of the agent or its card{" "}
          <TextInput
            required
            type="url"
            value={address}
            placeholder="https://agent.example.com"
            onChange={(event) => setAddress(event.target.value)}
          />
        </label>
        <label className="small">
          Name{" "}
          <TextInput value={name} placeholder={agentName(address)} onChange={(event) => setName(event.target.value)} />
        </label>
        <label className="small">
          Replies{" "}
          <Select compact value={mode} onChange={(event) => setMode(event.target.value as AskedAgent["mode"])}>
            {(Object.keys(MODE_LABEL) as AskedAgent["mode"][]).map((value) => (
              <option key={value} value={value}>
                {MODE_LABEL[value]}
              </option>
            ))}
          </Select>
        </label>
        {add.isError ? <div className="banner banner--error">{(add.error as Error).message}</div> : null}
        <Button type="submit" variant="primary" disabled={add.isPending || !address.trim()} data-permission="sources.manage">
          {add.isPending ? "Reading its card…" : "Add agent"}
        </Button>
      </form>
    </section>
  );
}

function Agent({ row, scope, onDone }: { row: AskedAgent; scope: SettingScope; onDone: () => void }) {
  const decide = useMutation({
    mutationFn: (decision: "approve" | "reject" | "recheck") => agents.review(row.name, decision, scope),
    onSuccess: onDone,
  });
  const remove = useMutation({ mutationFn: () => agents.remove(row.name, scope), onSuccess: onDone });
  const failed = (decide.error ?? remove.error) as Error | null;
  const pill = cardPill(row);
  const held = row.agent?.status === "quarantined";
  return (
    <div className="agent-row" data-testid={`agent-${row.name}`}>
      <div className="controls-card__head">
        <strong>{row.agent?.name ?? row.name}</strong>
        <span className="pill">{MODE_LABEL[row.mode]}</span>
        <span className={`pill ${pill.tone}`}>{pill.label}</span>
      </div>
      <p className="muted small">
        <code>{row.key}</code> · {row.endpoint}
        {row.calls ? ` · ${row.calls.calls_24h} asked in the last day` : ""}
      </p>
      {row.description ? <p className="small">{row.description}</p> : null}
      {held && row.agent ? (
        <>
          <p className="small">It is not asked until you decide. The checks found:</p>
          <ul className="small">
            {row.agent.findings.map((finding, index) => (
              <li key={index}>{finding.detail}</li>
            ))}
          </ul>
        </>
      ) : null}
      {failed ? <div className="banner banner--error">{failed.message}</div> : null}
      <div className="button-row" data-permission="sources.manage">
        {held ? (
          <>
            <Button size="small" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>
              Approve this card
            </Button>
            <Button size="small" disabled={decide.isPending} onClick={() => decide.mutate("reject")}>
              Keep it held
            </Button>
          </>
        ) : null}
        <Button size="small" disabled={decide.isPending} onClick={() => decide.mutate("recheck")}>
          Check the card again
        </Button>
        <Button
          size="small"
          disabled={remove.isPending}
          onClick={() => {
            if (window.confirm(`Remove ${row.name}? Replies kept from it are removed too.`)) remove.mutate();
          }}
        >
          Remove
        </Button>
      </div>
    </div>
  );
}

function Tasks({ scope }: { scope: SettingScope }) {
  const tasks = useQuery({
    queryKey: ["agent-tasks", scope?.knowledgeBase ?? null],
    queryFn: () => agents.tasks(scope),
    retry: false,
  });
  const rows = tasks.data?.tasks ?? [];
  if (!rows.length) return null;
  const priced = rows.some((row) => row.cost_micros != null);
  return (
    <section className="section controls-card" aria-labelledby="agent-tasks-title">
      <h2 className="section__title" id="agent-tasks-title">
        Tasks from other agents
      </h2>
      <div className="agent-tasks">
        <table className="data-table">
          <thead>
            <tr>
              <th>When</th>
              <th>Caller</th>
              <th>Question</th>
              <th>State</th>
              <th>Took</th>
              {priced ? <th>Cost</th> : null}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.task_id}>
                <td className="small">{new Date(row.created_at).toLocaleString()}</td>
                <td className="small">{row.principal}</td>
                <td className="small">{row.question}</td>
                <td className="small">{taskState(row.state)}</td>
                <td className="small">{duration(row.duration_ms)}</td>
                {priced ? (
                  <td className="small">{row.cost_micros == null ? "–" : `$${(row.cost_micros / 1e6).toFixed(4)}`}</td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
