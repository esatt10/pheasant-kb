import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { Button, TextInput } from "../components/form";

interface DirectoryBrowserProps {
  path: string | null;
  onNavigate: (path: string | null) => void;
  onChoose: (path: string) => void;
  allowFiles?: boolean;
}

export function DirectoryBrowser({ path, onNavigate, onChoose, allowFiles = false }: DirectoryBrowserProps) {
  const [manualPath, setManualPath] = useState("");
  const listing = useQuery({
    queryKey: ["fs", path],
    queryFn: () => api.fsList(path ?? undefined),
  });

  return (
    <div className="dir-browser">
      <div className="dir-browser__bar">
        <span className="muted small">{listing.data?.path ?? "Allowlisted roots"}</span>
        {listing.data?.parent && (
          <Button variant="ghost" onClick={() => onNavigate(listing.data!.parent)}>
            ↑ up
          </Button>
        )}
        {path && (
          <Button variant="ghost" onClick={() => onNavigate(null)}>
            ⌂ roots
          </Button>
        )}
      </div>
      <form
        className="dir-browser__open"
        onSubmit={(event) => {
          event.preventDefault();
          if (manualPath.trim()) onNavigate(manualPath.trim());
        }}
      >
        <TextInput
          aria-label="Open a path"
          value={manualPath}
          onChange={(event) => setManualPath(event.target.value)}
          placeholder="Open a container-visible path, e.g. /workspace or /exports"
        />
        <Button size="small" type="submit">
          open
        </Button>
      </form>
      {listing.isError && <p className="error">{(listing.error as Error).message}</p>}
      <ul className="dir-list">
        {listing.data?.entries.map((entry) => (
          <li key={entry.path} className="dir-row">
            <Button variant="plain" className="dir-row__name"
              disabled={!entry.is_dir}
              onClick={() => entry.is_dir && onNavigate(entry.path)}
            >
              {entry.is_dir ? "📁" : "📄"} {entry.name}
              {entry.mounted === false && <span className="muted small"> (not mounted)</span>}
            </Button>
            {(entry.is_dir || allowFiles) && (
              <Button size="small" onClick={() => onChoose(entry.path)}>
                choose
              </Button>
            )}
          </li>
        ))}
      </ul>
      {listing.data?.path && (
        <Button variant="primary" onClick={() => onChoose(listing.data!.path!)}>
          Use this directory
        </Button>
      )}
    </div>
  );
}
