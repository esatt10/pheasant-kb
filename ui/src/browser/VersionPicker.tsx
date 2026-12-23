import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { DocumentContent, DocumentVersion } from "../api/types";
import { dayLabel } from "../chat/trustModel";
import { Button, Select } from "../components/form";
import { usePermissions } from "../state/permissions";
import { PastPagesControl } from "./PastPages";
import { holds, versionKey, versionLabel } from "./versions";

export function VersionPicker({
  source,
  path,
  asOf,
  onPick,
}: {
  source: string;
  path: string;
  asOf: string | null;
  onPick: (instant: string | null) => void;
}) {
  const { can } = usePermissions();
  const history = useQuery({
    queryKey: ["document-versions", source, path],
    queryFn: () => api.documentVersions({ source, path }),
    retry: false,
  });
  if (!history.data?.history.enabled) return null;
  const { versions, document } = history.data;
  const shown = versions.find((version: DocumentVersion) => (asOf ? holds(version, asOf) : version.current));
  const fillable = document.past_pages && can("sources.manage");
  if (versions.length < 2 && !asOf && !fillable) return null;
  return (
    <span className="version-picker">
      {versions.length > 1 || asOf ? (
        <Select
          plain
          aria-label="Version"
          title="Read this document as it was before"
          value={shown ? versionKey(shown) : ""}
          onChange={(event) => {
            const picked = versions.find((version: DocumentVersion) => versionKey(version) === event.target.value);
            onPick(picked?.as_of ?? null);
          }}
        >
          {shown ? null : <option value="">As of {dayLabel(asOf)}</option>}
          {versions.map((version: DocumentVersion) => (
            <option key={versionKey(version)} value={versionKey(version)}>
              {versionLabel(version)}
            </option>
          ))}
        </Select>
      ) : null}
      {fillable ? <PastPagesControl source={source} documents={[path]} label="Get an older version" /> : null}
    </span>
  );
}

export function PastBanner({ data, onLatest }: { data: DocumentContent; onLatest: () => void }) {
  const mark = data.document.version;
  const since = mark?.removed_since
    ? "It has been removed since."
    : mark?.current
      ? "It has not changed since."
      : "It has changed since.";
  return (
    <div className="viewer__focus" role="status">
      <span>
        As it was on {dayLabel(data.as_of?.instant)}. {since}
      </span>
      {mark?.removed_since ? null : (
        <Button variant="plain" className="link-button" onClick={onLatest}>
          show latest
        </Button>
      )}
    </div>
  );
}
