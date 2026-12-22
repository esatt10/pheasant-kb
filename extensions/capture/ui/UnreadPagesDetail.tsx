import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@pheasant/ui/api/client";
import type { ActivityItem } from "@pheasant/ui/activity/model";
import { Button, serviceErrorMessage } from "@pheasant/ui/components/form";
import { captureApi } from "./api";
import { dayLabel, hostOf } from "./model";

export function UnreadPagesDetail({ item, onChanged }: { item: ActivityItem; onChanged: () => void }) {
  const [confirming, setConfirming] = useState(false);
  const held = item.attention;
  const dismissSite = useMutation({
    mutationFn: (site: string) => api.clearExtensionActivity(`${item.id}|${site}`),
    onSuccess: onChanged,
  });
  const drop = useMutation({
    mutationFn: (source: string) => captureApi.dropPages(source),
    onSuccess: () => {
      setConfirming(false);
      onChanged();
    },
  });
  if (!held) return null;
  const failure = dismissSite.error ?? drop.error;
  const pages = `${held.pages} ${held.pages === 1 ? "page" : "pages"}`;
  return (
    <div className="unread-pages">
      <p className="small">
        These pages are not in your answers.
        {held.expires_at ? ` This note closes itself on ${dayLabel(held.expires_at)}; the count stays on the source.` : ""}
      </p>
      <ul className="unread-pages__ways small">
        <li>
          <strong>Read them with your browser.</strong> <Link to="/captures">Connect the extension</Link>, open it and
          choose Review.
        </li>
        <li>
          <strong>Upload them.</strong> Save the pages as files and add them on <Link to="/sources">Sources</Link>.
        </li>
        {item.clearable ? (
          <li>
            <strong>Drop them.</strong>{" "}
            {confirming ? (
              <>
                Take {pages} off {held.source}?{" "}
                <Button size="small" variant="danger" pending={drop.isPending} onClick={() => drop.mutate(held.source)}>
                  Yes, drop them
                </Button>{" "}
                <Button size="small" variant="ghost" onClick={() => setConfirming(false)}>
                  Keep them
                </Button>
              </>
            ) : (
              <Button size="small" variant="ghost" onClick={() => setConfirming(true)}>
                Take them off the source
              </Button>
            )}
          </li>
        ) : null}
      </ul>
      {failure ? <p className="error small">{serviceErrorMessage(failure, "That change was not saved.")}</p> : null}
      <details>
        <summary className="small">
          Show {held.site_count === 1 ? "the site" : `all ${held.site_count} sites`}
        </summary>
        <ul className="unread-pages__sites small">
          {held.sites.map((site) => (
            <li key={site.site}>
              <span>
                <strong>{hostOf(site.site)}</strong> · {site.why}
              </span>
              {item.clearable ? (
                <Button
                  size="small"
                  variant="ghost"
                  aria-label={`Dismiss ${hostOf(site.site)}`}
                  pending={dismissSite.isPending && dismissSite.variables === site.site}
                  onClick={() => dismissSite.mutate(site.site)}
                >
                  Dismiss
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
