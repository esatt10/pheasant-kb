import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAim } from "../agent/aim";
import { Button, SegmentedControl, serviceErrorMessage } from "../components/form";
import { SkeletonRows } from "../components/Skeleton";
import { proposalsApi } from "./api";
import { howOften, inWords, missing, STATUSES, type Proposal, type ProposalStatus } from "./model";
import "../findings/findings.css";

export function ProposalsPanel() {
  const [status, setStatus] = useState<ProposalStatus>("pending");
  const listing = useQuery({ queryKey: ["proposals", status], queryFn: () => proposalsApi.list(status), refetchInterval: 60_000 });
  const shown = STATUSES.find((entry) => entry.value === status) ?? STATUSES[0];
  const data = listing.data;
  return (
    <section className="findings" aria-label="Proposed records">
      <p className="muted">
        What Pheasant noticed from the questions people ask. Nothing changes until someone accepts one; then everyone&apos;s searches use it.
      </p>
      {data && !data.learning ? (
        <p className="findings__state-reason" role="note">
          Learning from use is off here, so nothing new is proposed. It is turned on in the configuration, under artifacts, learning, formation.
        </p>
      ) : null}
      <SegmentedControl
        className="findings__states"
        aria-label="Proposed records by state"
        value={status}
        onChange={setStatus}
        options={STATUSES.map(({ value, label }) => ({ value, label: data?.counts[value] ? `${label} (${data.counts[value]})` : label }))}
      />
      {listing.isLoading ? <SkeletonRows label="Loading proposed records" /> : null}
      {listing.isError ? <p className="error" role="alert">{serviceErrorMessage(listing.error)}</p> : null}
      {data && !data.candidates.length ? <p className="muted">{shown.empty}</p> : null}
      <ul className="findings__list">
        {(data?.candidates ?? []).map((proposal) => (
          <ProposalRow key={proposal.id} proposal={proposal} canReview={data!.can_review} />
        ))}
      </ul>
    </section>
  );
}

function ProposalRow({ proposal, canReview }: { proposal: Proposal; canReview: boolean }) {
  const queryClient = useQueryClient();
  const { at } = useAim();
  const [asking, setAsking] = useState(false);
  const [open, setOpen] = useState(false);
  const { what, effect } = inWords(proposal);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["proposals"] });
  const decide = useMutation({
    mutationFn: async (choice: "accept" | "reject") => {
      if (choice === "accept") return at(() => proposalsApi.accept(proposal.id));
      const answer = await at(() => proposalsApi.reject(proposal.id));
      if (!answer.rejected) throw new Error("Someone already decided this one.");
      return answer;
    },
    onSuccess: refresh,
    onError: refresh,
  });
  return (
    <li className="findings__item" data-proposal={proposal.id}>
      <p className="findings__text">{what}</p>
      <p className="muted small">{howOften(proposal)}</p>
      {proposal.status === "pending" ? <p className="small">If accepted: {effect}</p> : null}
      {proposal.admitted_by ? (
        <p className="muted small">Decided by {proposal.admitted_by}{proposal.decided_at ? ` on ${proposal.decided_at.slice(0, 10)}` : ""}</p>
      ) : null}
      {asking ? <p className="small" role="note">Pheasant will never propose this again. This can&apos;t be undone.</p> : null}
      <div className="findings__actions">
        {canReview && proposal.status === "pending" && !asking ? (
          <>
            <Button variant="primary" data-permission="artifacts.manage" pending={decide.isPending} onClick={() => decide.mutate("accept")}>Accept</Button>
            <Button data-permission="artifacts.manage" disabled={decide.isPending} onClick={() => setAsking(true)}>Reject</Button>
          </>
        ) : null}
        {asking ? (
          <>
            <Button variant="danger" data-permission="artifacts.manage" pending={decide.isPending} onClick={() => decide.mutate("reject")}>Reject for good</Button>
            <Button onClick={() => setAsking(false)}>Cancel</Button>
          </>
        ) : null}
        {canReview && !asking ? (
          <Button aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide the questions" : "Show the questions"}</Button>
        ) : null}
      </div>
      {open ? <Questions id={proposal.id} /> : null}
      {decide.isError ? <p className="error small" role="alert">{serviceErrorMessage(decide.error)}</p> : null}
    </li>
  );
}

function Questions({ id }: { id: string }) {
  const evidence = useQuery({ queryKey: ["proposal-evidence", id], queryFn: () => proposalsApi.evidence(id) });
  if (evidence.isLoading) return <SkeletonRows label="Loading the questions" />;
  if (evidence.isError) return <p className="error small" role="alert">{serviceErrorMessage(evidence.error)}</p>;
  const { interactions, named, found } = evidence.data!;
  const gone = missing(named, found);
  return (
    <div>
      <ul className="findings__parts small">
        {interactions.map((call) => (
          <li key={call.id}>
            {call.query_text || "A question whose words weren't kept"}{" "}
            <span className="muted">{call.started_at.slice(0, 10)}, {call.result_count ?? 0} found</span>
          </li>
        ))}
      </ul>
      {gone ? <p className="muted small">{gone}</p> : null}
    </div>
  );
}
