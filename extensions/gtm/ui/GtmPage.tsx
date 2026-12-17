import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { api, onKnowledgeBaseChanged } from "@pheasant/ui/api/client";
import { SourceSyncProgress } from "@pheasant/ui/components/SyncProgress";
import { GtmRegistration } from "./GtmRegistration";
import { GtmCatalog, isGtmCatalog } from "./GtmCatalog";
import "./workspace.css";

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
    // Activity refreshes ["sources"] when a sync starts or ends; only a running one ticks.
    refetchInterval: (query) => query.state.data?.some((source) => source.syncing) ? 1000 : false,
  });
  const catalogs = (sources.data ?? []).filter(isGtmCatalog).sort((a, b) => a.name.localeCompare(b.name));
  const requested = search.get("catalog");
  const catalog = requested ? catalogs.find((source) => source.name === requested) : catalogs[0];

  return (
    <div className="page crm-page">
      <header className="crm-heading">
        <div><small>GTM / Account research</small><h1>{search.get("company")?"Company record":"Companies"}</h1></div>
        <span className="crm-spacer"/>
        {catalogs.length>0&&<label className="crm-source"><span>Catalog</span>
          <select value={catalog?.name??""} onChange={e=>setSearch({catalog:e.target.value})}>
            {!catalog&&<option value="" disabled>Select a catalog</option>}
            {catalogs.map(c=><option key={c.name} value={c.name}>{c.name.split("~").pop()}</option>)}
          </select></label>}
        <Link to="/sources" className="btn">Manage sources</Link>
        <button className="btn btn--primary" data-permission="sources.manage" onClick={()=>setShowAdd(true)}>{catalog?"+ Add company":"+ Create catalog"}</button>
      </header>
      {sources.isLoading ? <p className="muted">Loading catalogs…</p> : null}
      {sources.error ? <p className="error" role="alert">{sources.error.message}</p> : null}
      {!search.get("company") && catalog?.progress && catalog.syncing ? <SourceSyncProgress row={catalog.progress} /> : null}
      {catalog ? <GtmCatalog key={catalog.name} source={catalog.name} selected={search.get("company")} /> : null}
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
