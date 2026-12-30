import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAim } from "../agent/aim";
import { PickItem, itemMark } from "../agent/OpenItem";
import { Button, Field, SegmentedControl, TextArea, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { findingsApi, type Finding, type FindingState } from "./api";
import { canConfirm, canReject, kindLabel, STATES, whoLeft } from "./model";
import { PageLinks } from "./PageLinks";
import "./findings.css";

export function FindingsPanel() {
  const [state, setState] = useState<FindingState>("proposed");
  const listing = useQuery({ queryKey: ["findings", state], queryFn: () => findingsApi.list(state), refetchInterval: 60_000 });
  const shown = STATES.find((entry) => entry.value === state) ?? STATES[0];
  return (
    <section className="findings" aria-label="Findings">
      <p className="muted">
        What agents learned and want others to know. Nobody else&apos;s agent sees a finding until a person confirms it.
      </p>
      <SegmentedControl
        className="findings__states"
        aria-label="Findings by state"
        value={state}
        onChange={setState}
        options={STATES.map(({ value, label }) => ({ value, label }))}
      />
      {listing.isLoading ? <SkeletonRows label="Loading findings" /> : null}
      {listing.isError ? <p className="error" role="alert">{serviceErrorMessage(listing.error)}</p> : null}
      {listing.data && !listing.data.findings.length ? <p className="muted">{shown.empty}</p> : null}
      <ul className="findings__list">
        {(listing.data?.findings ?? []).map((finding) => (
          <FindingRow key={finding.id} finding={finding} canReview={listing.data!.can_review} />
        ))}
      </ul>
    </section>
  );
}

type Asking = "reject" | "flag" | "edit" | null;

export function FindingRow({ finding, canReview, onSettled }: { finding: Finding; canReview: boolean; onSettled?: (choice: "confirm" | "reject" | "flag") => void }) {
  const queryClient = useQueryClient();
  const { at } = useAim();
  const [asking, setAsking] = useState<Asking>(null);
  const [words, setWords] = useState("");
  const done = () => {
    setAsking(null);
    setWords("");
    return queryClient.invalidateQueries({ queryKey: ["findings"] });
  };
  const decide = useMutation({
    mutationFn: (choice: "confirm" | "reject" | "flag") =>
      at(() =>
        choice === "flag"
          ? findingsApi.flag(finding.id, words)
          : findingsApi.review(finding.id, {
              action: choice,
              version: finding.version,
              ...(choice === "reject" ? { reason: words } : asking === "edit" ? { text: words } : {}),
            }),
      ),
    onSuccess: (_found, choice) => {
      onSettled?.(choice);
      return done();
    },
    onError: () => queryClient.invalidateQueries({ queryKey: ["findings"] }),
  });
  const ask = (next: Asking) => {
    setAsking(next);
    setWords(next === "edit" ? finding.text : "");
  };
  return (
    <li className="findings__item" data-finding={finding.id} {...itemMark("finding", finding.id)}>
      <p className="findings__text"><PickItem kind="finding" id={finding.id} name={finding.text} />{finding.text}</p>
      <p className="muted small">
        <span className="findings__kind">{kindLabel(finding.kind)}</span> {whoLeft(finding)}
      </p>
      {finding.reason ? <p className="small">Why: {finding.reason}</p> : null}
      {finding.state_reason ? <p className="small findings__state-reason">{finding.state_reason}</p> : null}
      {finding.decided_by ? <p className="muted small">Decided by {finding.decided_by}</p> : null}
      <PageLinks pages={finding.evidence} />
      {asking ? (
        <div className="findings__form">
          <Field label={asking === "edit" ? "The finding, as it should read" : asking === "flag" ? "What looks wrong?" : "Why not? The agent reads this."}>
            <TextArea rows={3} value={words} autoFocus onChange={(event) => setWords(event.target.value)} />
          </Field>
          <div className="findings__actions">
            <Button
              variant="primary"
              pending={decide.isPending}
              disabled={!words.trim()}
              onClick={() => decide.mutate(asking === "edit" ? "confirm" : asking)}
            >
              {asking === "edit" ? "Confirm with these words" : asking === "flag" ? "Flag it" : "Reject"}
            </Button>
            <Button onClick={() => setAsking(null)}>Cancel</Button>
          </div>
        </div>
      ) : (
        <div className="findings__actions">
          {canReview && canConfirm(finding.state) ? (
            <>
              <Button variant="primary" data-permission="artifacts.manage" pending={decide.isPending} onClick={() => decide.mutate("confirm")}>
                Confirm
              </Button>
              <Button data-permission="artifacts.manage" onClick={() => ask("edit")}>
                Edit, then confirm
              </Button>
            </>
          ) : null}
          {canReview && canReject(finding.state) ? (
            <Button data-permission="artifacts.manage" onClick={() => ask("reject")}>
              Reject
            </Button>
          ) : null}
          {finding.state === "shared" ? <Button onClick={() => ask("flag")}>Looks wrong</Button> : null}
        </div>
      )}
      {decide.isError ? <p className="error small" role="alert">{serviceErrorMessage(decide.error)}</p> : null}
    </li>
  );
}
