import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api, onKnowledgeBaseChanged } from "@pheasant/ui/api/client";
import { pollWhile } from "@pheasant/ui/api/polling";
import type { SourceRecord } from "@pheasant/ui/api/types";
import { SkeletonRows } from "@pheasant/ui/components/Skeleton";
import { SourceSyncProgress } from "@pheasant/ui/components/SyncProgress";
import { GtmRegistration } from "./GtmRegistration";
import { GtmCatalog } from "./GtmCatalog";
import { isGtmCatalog } from "./catalog";
import "./workspace.css";
import { Button, Select } from "@pheasant/ui/components/form";

export function GtmPage() {
  const [search, setSearch] = useSearchParams();
  useEffect(() => onKnowledgeBaseChanged(() => {
    setSearch((current) => {
      const next = new URLSearchParams(current);
      next.delete("catalog");
      next.delete("company");
      next.delete("add");
      return next;
    }, { replace: true });
  }), [setSearch]);
  const showAdd = search.get("add") === "1";
  const setShowAdd = (open: boolean) => {
    const params = new URLSearchParams(search);
    if (open) params.set("add", "1");
    else params.delete("add");
    setSearch(params, { replace: true });
  };
  const sources = useQuery({
    queryKey: ["sources"],
    queryFn: api.sources,
    refetchInterval: pollWhile<SourceRecord[]>((data) => data?.some((source) => source.syncing) ? 1000 : false),
  });
  const catalogs = (sources.data ?? []).filter(isGtmCatalog).sort((a, b) => a.name.localeCompare(b.name));
  const requested = search.get("catalog");
  const catalog = requested ? catalogs.find((source) => source.name === requested) : catalogs[0];

  const shown = catalog?.name ?? (sources.isLoading ? requested : null);

  return (
    <div className="page crm-page">
      <header className="crm-heading">
        <div><small>GTM / Account research</small><h1>{search.get("company")?"Company record":"Companies"}</h1></div>
        <span className="crm-spacer"/>
        {catalogs.length>0&&<label className="crm-source"><span>Catalog</span>
          <Select plain value={catalog?.name??""} onChange={e=>setSearch({catalog:e.target.value})}>
            {!catalog&&<option value="" disabled>Select a catalog</option>}
            {catalogs.map(c=><option key={c.name} value={c.name}>{c.name.split("~").pop()}</option>)}
          </Select></label>}
        <Link to="/sources" className="btn">Manage sources</Link>
        <Button variant="primary" data-permission="sources.manage" onClick={()=>setShowAdd(true)}>{catalog?"+ Add company":"+ Create catalog"}</Button>
      </header>
      {sources.isLoading && !requested ? <SkeletonRows label="Loading catalogs" /> : null}
      {sources.error ? <p className="error" role="alert">{sources.error.message}</p> : null}
      {!search.get("company") && catalog?.progress && catalog.syncing ? <SourceSyncProgress row={catalog.progress} /> : null}
      {shown ? <GtmCatalog key={shown} source={shown} selected={search.get("company")} /> : null}
      {sources.isSuccess && !catalog ? <p className="muted">
        {requested ? "This catalog is unavailable." : "Add a company to create your first GTM catalog."}
      </p> : null}
      {showAdd ? <GtmRegistration catalogOnly catalogName={catalog?.name} onClose={() => setShowAdd(false)}
        onGtmRegistered={(name, company) => {
          const params = new URLSearchParams(search);
          params.set("catalog", name);
          if (company) params.set("company", company);
          params.delete("add");
          setSearch(params, { replace: true });
        }} /> : null}
    </div>
  );
}
