import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { request } from "../api/client";
import { Button } from "../components/form";

interface Use {
  kind: string;
  label: string;
  id: string;
  title: string;
  person: string | null;
  yours: boolean;
  changed_since: boolean;
  link: string | null;
}

interface Uses {
  used_by: Use[];
  count: number;
  hidden: number;
}

export function UsedBy({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const found = useQuery({
    queryKey: ["reliance", id],
    queryFn: () => request<Uses>(`/documents/${encodeURIComponent(id).replace(/%2F/gi, "/")}/reliance`),
    retry: false,
  });
  const uses = found.data;
  if (!uses || !(uses.count + uses.hidden)) return null;
  const total = uses.count + uses.hidden;
  return (
    <div className="usedby">
      <Button variant="ghost" size="small" aria-expanded={open} onClick={() => setOpen(!open)}>
        Used by {total} {total === 1 ? "item" : "items"}
      </Button>
      {open ? (
        <ul>
          {uses.used_by.map((use) => (
            <li key={`${use.kind}/${use.id}`} className="small">
              {use.label}: {use.link ? <Link to={use.link}>{use.title || use.id}</Link> : use.title || use.id}
              {use.yours ? " (yours)" : ""}
              {use.changed_since ? <span className="usedby__changed"> This page changed since.</span> : null}
            </li>
          ))}
          {uses.hidden ? <li className="muted small">{uses.hidden} more that you cannot open</li> : null}
        </ul>
      ) : null}
    </div>
  );
}
