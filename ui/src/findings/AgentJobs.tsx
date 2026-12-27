import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, serviceErrorMessage } from "../components/form";
import { findingsApi, type AgentJob } from "./api";
import { jobProgress } from "./model";
import "./findings.css";

export function AgentJobs() {
  const jobs = useQuery({ queryKey: ["agent-jobs"], queryFn: findingsApi.jobs, refetchInterval: 30_000 });
  const list = jobs.data?.jobs ?? [];
  if (!list.length) return null;
  return (
    <section className="activity__group" aria-label="Agents working together">
      <h2 className="activity__group-title">Agents working together</h2>
      <ul className="findings__list">
        {list.slice(0, 10).map((job) => (
          <JobRow key={job.job} job={job} />
        ))}
      </ul>
    </section>
  );
}

function JobRow({ job }: { job: AgentJob }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const detail = useQuery({ queryKey: ["agent-jobs", job.job], queryFn: () => findingsApi.job(job.job), enabled: open });
  const close = useMutation({
    mutationFn: () => findingsApi.closeJob(job.job),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["agent-jobs"] }),
  });
  return (
    <li className="findings__item">
      <Button variant="plain" className="findings__job" aria-expanded={open} onClick={() => setOpen(!open)}>
        <strong>{job.task}</strong>
        <span className="muted small">{jobProgress(job)}</span>
      </Button>
      {open && detail.data ? (
        <>
          <ul className="findings__parts">
            {detail.data.parts.map((part) => (
              <li key={part.part}>
                {part.title} <span className="muted small">{part.state}{part.agent ? `, ${part.agent}` : ""}</span>
              </li>
            ))}
          </ul>
          {detail.data.findings.map((finding) => (
            <p key={finding.id} className="small">{finding.text}</p>
          ))}
          {!job.closed_at ? (
            <Button size="small" pending={close.isPending} onClick={() => close.mutate()}>
              End this job
            </Button>
          ) : null}
        </>
      ) : null}
      {close.isError ? <p className="error small" role="alert">{serviceErrorMessage(close.error)}</p> : null}
    </li>
  );
}
