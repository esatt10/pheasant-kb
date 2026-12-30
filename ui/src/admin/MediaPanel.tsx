import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { media, type MediaStatus } from "../api/media";
import { Button, Checkbox, Select } from "../components/form";
import { clock, progressSays } from "../browser/moments";

const dollars = (value: number) => (value > 0 && value < 0.01 ? "under $0.01" : `$${value.toFixed(2)}`);

export function MediaPanel() {
  const queries = useQueryClient();
  const status = useQuery({ queryKey: ["media-status"], queryFn: () => media.status(), refetchInterval: 15_000 });
  const done = () => queries.invalidateQueries({ queryKey: ["media-status"] });
  const approve = useMutation({ mutationFn: (most: number) => media.approve(most), onSuccess: done });
  const retry = useMutation({ mutationFn: (document: string) => media.retry(document), onSuccess: done });
  if (status.isLoading) return <span className="spinner" />;
  if (!status.data) return <div className="banner banner--error">{(status.error as Error).message}</div>;
  const held = status.data;
  const failed = approve.error ?? retry.error;
  return (
    <>
      <section className="section controls-card" aria-label="Reading">
        <h2 className="section__title">Reading</h2>
        <p role="status">
          {held.says || (held.on ? "Nothing waits to be read." : "Pages, pictures and recordings are not read here.")}
        </p>
        <p className="muted small">
          {held.read.toLocaleString()} read
          {held.total_ms ? `, ${clock(held.read_ms)} of ${clock(held.total_ms)} of video and sound` : ""}
          {`, ${dollars(held.spent_dollars)} spent`}
          {held.unreadable ? `, ${held.unreadable} can't be read` : ""}
        </p>
        {held.needs_approval ? (
          <Button variant="primary" data-permission="security.manage" disabled={approve.isPending} onClick={() => approve.mutate(held.approval_dollars)}>
            Read them for about {dollars(held.approval_dollars)}
          </Button>
        ) : null}
        {failed ? <p className="error small" role="alert">{(failed as Error).message}</p> : null}
      </section>
      <Files status={held} busy={retry.isPending} onRetry={(document) => retry.mutate(document)} />
      <Sources status={held} onChanged={done} />
      <section className="section controls-card" aria-label="Outside services">
        <h2 className="section__title">Outside services</h2>
        <ul className="settings-list">
          {Object.entries(held.services).map(([id, one]) => (
            <li key={id} className="settings-list__row">
              <div>
                <strong>{one.service}</strong>
                <p className="muted small">{one.does}</p>
              </div>
              <span className={`state-chip state-chip--${one.connected ? "ok" : "off"}`}>{one.connected ? "Connected" : "Not connected"}</span>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

function Files({ status, busy, onRetry }: { status: MediaStatus; busy: boolean; onRetry: (document: string) => void }) {
  if (!status.files_not_read.length) return null;
  return (
    <section className="section controls-card" aria-label="Files not read yet">
      <h2 className="section__title">Files not read yet</h2>
      <ul className="settings-list">
        {status.files_not_read.map((file) => (
          <li key={file.document} className="settings-list__row">
            <div>
              <strong>{file.path}</strong>
              <p className={file.state === "unreadable" ? "error small" : "muted small"}>
                {progressSays(file.state, file.reason)}
                {file.state === "reading" && file.total ? ` ${file.done} of ${file.total} parts.` : ""}
              </p>
            </div>
            {file.state === "unreadable" ? (
              <Button size="small" data-permission="sources.manage" disabled={busy} aria-label={`Try ${file.path} again`} onClick={() => onRetry(file.document)}>Try again</Button>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Sources({ status, onChanged }: { status: MediaStatus; onChanged: () => void }) {
  const change = useMutation({
    mutationFn: ({ name, ...choice }: { name: string; needs_speakers?: boolean; sponsors?: string }) => media.source(name, choice),
    onSuccess: onChanged,
  });
  const recordings = status.sources.filter((one) => one.total_ms > 0);
  if (!recordings.length) return null;
  return (
    <section className="section controls-card" aria-label="Sources with recordings">
      <h2 className="section__title">Sources with recordings</h2>
      <ul className="settings-list">
        {recordings.map((one) => (
          <li key={one.source} className="settings-list__row">
            <div>
              <strong>{one.label}</strong>
              <p className="muted small">{one.says || `${clock(one.read_ms)} read`}</p>
            </div>
            <div className="settings-list__side">
              <Checkbox
                label="Who speaks matters"
                data-permission="sources.manage"
                checked={one.choices.needs_speakers}
                disabled={change.isPending}
                onChange={(event) => change.mutate({ name: one.source, needs_speakers: event.target.checked })}
              />
              <label className="small">
                Look for sponsor segments{" "}
                <Select data-permission="sources.manage" value={one.choices.sponsors} disabled={change.isPending} onChange={(event) => change.mutate({ name: one.source, sponsors: event.target.value })}>
                  <option value="auto">In online files only</option>
                  <option value="on">Yes</option>
                  <option value="off">No</option>
                </Select>
              </label>
            </div>
          </li>
        ))}
      </ul>
      {change.isError ? <p className="error small" role="alert">{(change.error as Error).message}</p> : null}
    </section>
  );
}
