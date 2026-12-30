import { Button, Checkbox, TextArea, TextInput } from "./form";
import { useEffect, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { AddressCheck, canAdd } from "./AddressCheck";
import { addressesIn, isPattern } from "../browser/moments";
import { CopyLine } from "./CopyLine";
import { UploadDrop } from "./UploadDrop";
import { SourceSignIn } from "../sources/Connections";
import { trackWrite } from "../state/receipts";

const EXAMPLES = [
  { label: "A folder", value: "/workspace/notes" },
  { label: "A git repo", value: "https://github.com/owner/repo" },
  { label: "A docs site", value: "https://docs.example.com/guide" },
  { label: "A SharePoint site", value: "https://contoso.sharepoint.com/sites/team" },
  { label: "A video or podcast", value: "https://www.youtube.com/watch?v=…" },
  { label: "Every subfolder", value: "/workspace/clients/*" },
];

export function QuickAdd({ onClose, onAdded, inline = false }: { onClose: () => void; onAdded: () => void; inline?: boolean }) {
  const [target, setTarget] = useState("");
  const [name, setName] = useState("");
  const [split, setSplit] = useState(false);
  const [connection, setConnection] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(
    () => typeof window === "undefined" || !window.matchMedia("(max-width: 859px)").matches,
  );

  const list = addressesIn(target);
  const several = list.length > 1;
  const [settled, setSettled] = useState(target);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(target), 600);
    return () => window.clearTimeout(timer);
  }, [target]);
  const asked = addressesIn(settled);
  const check = useQuery({
    queryKey: ["address-check", asked, connection],
    queryFn: () => api.checkAddresses(asked, connection ?? undefined),
    enabled: asked.length > 0 && !split && !asked.some(isPattern),
    retry: false,
    staleTime: 60_000,
  });
  const checked = settled === target ? check.data?.addresses ?? [] : [];

  const add = useMutation({
    mutationFn: () =>
      api.quickAdd({
        ...(several && !split ? { targets: list } : { target: target.trim() }),
        name: split || several ? undefined : name.trim() || undefined,
        split,
        sync_now: true,
        wait: false,
        connection: connection ?? undefined,
      }),
    onSuccess: (data) => {
      for (const token of data.visibility ?? []) {
        if (token?.source_id) trackWrite({ label: `Add ${token.source_id}`, source: token.source_id, token });
      }
      setTarget((data.refused ?? []).map((one) => one.address).join("\n"));
      setName("");
      setSplit(false);
      setConnection(null);
      if (!data.refused?.length || data.sources.length) onAdded();
    },
  });

  const looksLikePath = !several && /^([a-zA-Z]:[\\/]|[\\/~])/.test(target.trim());
  const hostPath = useQuery({
    queryKey: ["host-path", target.trim()],
    queryFn: () => api.hostPath(target.trim()),
    enabled: looksLikePath && target.trim().length > 2,
    retry: false,
    staleTime: 30_000,
  });
  const remedy = hostPath.data?.status === "not_mounted" ? hostPath.data.remedy : null;
  const preview = several ? null : inferTarget(target);

  return (
    <div className={inline ? "quick-add-inline" : "modal-scrim"} onClick={inline ? undefined : onClose}>
      <div className={inline ? `quick-add-inline__content${expanded ? "" : " quick-add-inline__content--collapsed"}` : "modal"} onClick={(event) => event.stopPropagation()}>
        <header className={inline ? "quick-add-inline__header" : "modal__header"}>
          <h2>Add a source</h2>
          {inline && <Button variant="ghost" className="quick-add-inline__toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            {expanded ? "Hide" : "Show"}
          </Button>}
          {!inline && <Button variant="icon" onClick={onClose} aria-label="Close">
            ✕
          </Button>}
        </header>

        <div className="form-grid">
          <label className="field">
            <span>Paste one or more paths, URLs, globs or connectors, one per line</span>
            <TextArea
              rows={several ? Math.min(8, list.length + 1) : 1}
              autoFocus={!inline}
              spellCheck={false}
              placeholder="/workspace/notes  ·  https://github.com/owner/repo  ·  gdrive:"
              value={target}
              onChange={(event) => {
                setTarget(event.target.value);
                if (!event.target.value.trim()) setConnection(null);
              }}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || event.shiftKey || several) return;
                event.preventDefault();
                if (target.trim() && !add.isPending) add.mutate();
              }}
            />
          </label>

          <AddressCheck
            checking={check.isFetching || settled !== target}
            found={checked}
            onSignIn={(address) => setTarget(address)}
            onRetry={() => void check.refetch()}
            onRemove={(address) => setTarget(list.filter((one) => one !== address).join("\n"))}
          />

          {preview && !split && (
            <label className="field">
              <span>Source name <span className="muted small">· optional · likely {preview.type}</span></span>
              <TextInput placeholder={preview.name} value={name}
                onChange={(event) => setName(event.target.value)} />
            </label>
          )}

          {(!inline || target.trim()) && <SourceSignIn
            target={target}
            value={connection}
            onChange={setConnection}
            onTarget={setTarget}
          />}

          <details className="quick-add-options">
            <summary>More options and examples</summary>
          <div className="sources-strip">
            {EXAMPLES.map((example) => (
              <Button variant="plain"
                key={example.value}
                className="source-chip"
                onClick={() => setTarget(example.value)}
              >
                <span className="source-chip__label">
                  {example.label}: {example.value}
                </span>
              </Button>
            ))}
          </div>

          <label className="checkbox">
            <Checkbox
              checked={split}
              onChange={(event) => setSplit(event.target.checked)}
            />
            Index each subfolder as its own source
          </label>

          <p className="muted small" style={{ margin: 0 }}>
            pheasant detects what it is — repository, Obsidian vault, notes folder,
            document folder, web collection, SharePoint or OneDrive link, or connector —
            then indexes it. A second link into the same SharePoint site joins it.
            Follow indexing progress in Activity.
          </p>

          </details>

          {remedy ? (
            <div className="banner banner--warn" style={{ marginBottom: 0 }}>
              <strong>That path is not visible inside this container.</strong>
              <p className="small" style={{ margin: "6px 0" }}>
                It exists on your machine, but pheasant runs in a container and only
                sees what is mounted into it. Add the mount, restart, and this path
                becomes <code>{remedy.container_path}</code>:
              </p>
              <CopyLine command={remedy.cli} />
              <p className="muted small" style={{ margin: "6px 0 0" }}>
                That writes the bind mount into <code>docker-compose.override.yml</code>{" "}
                and allow-lists the path. By hand, the compose volume is{" "}
                <code>{remedy.compose_volume}</code>. Or skip mounting entirely and
                upload the files below.
              </p>
            </div>
          ) : null}

          {hostPath.data?.status === "visible" &&
          hostPath.data.container_path !== hostPath.data.host_path ? (
            <div className="banner" style={{ marginBottom: 0 }}>
              That path is mounted here as <code>{hostPath.data.container_path}</code> —
              pheasant will index it from there.
            </div>
          ) : null}

          <details className="upload-fallback">
            <summary>Upload files, a folder or an archive</summary>
            <p className="muted small" style={{ margin: "8px 0" }}>
              No path, no mount. Files, folders and archives (ZIP, .tar, .tar.gz,
              .tgz, .tar.bz2, .tar.xz) become a normal source; supported files
              inside an archive's folders are indexed separately.
            </p>
            <UploadDrop
              onUploaded={() => {
                onAdded();
                onClose();
              }}
            />
          </details>

          {target.trim() && <p className="muted small" style={{ margin: 0 }}>
            Search and chat may slow down while a large source indexes.
          </p>}

          {add.isError ? (
            <div className="banner banner--error" role="alert" style={{ marginBottom: 0 }}>
              {(add.error as Error).message}
            </div>
          ) : null}
        </div>

        <div className="modal__footer">
          {!inline && <Button onClick={onClose}>
            Cancel
          </Button>}
          <Button variant="primary"
            data-permission="sources.manage"
            onClick={() => add.mutate()}
            disabled={!target.trim() || add.isPending || !canAdd(checked)}
          >
            {add.isPending ? "Registering…" : several ? `Add ${checked.length ? checked.filter((one) => one.readable).length : list.length} sources` : "Add and index"}
          </Button>
        </div>
      </div>
    </div>
  );
}

function inferTarget(value: string): { type: string; name: string } | null {
  const target = value.trim();
  if (!target) return null;
  const type = /^(https?:\/\/|git@)/i.test(target) ? (/github\.com|gitlab\.com|\.git(?:$|[?#])/i.test(target) ? "git repository" : "web source") : /^[a-z][a-z0-9+.-]*:/i.test(target) && !/^[a-z]:[\\/]/i.test(target) ? "connector" : "path";
  const name = target.replace(/[?#].*$/, "").replace(/[\\/]+$/, "").split(/[\\/:]/).pop()?.replace(/\.git$/, "") || target;
  return { type, name };
}
