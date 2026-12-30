import type { SourceRecord } from "@pheasant/ui/api/types";

export function isGtmCatalog(source: SourceRecord): boolean {
  if (source.type !== "gtm_research" || !source.config_json) return false;
  try { const config = JSON.parse(source.config_json); return (config.extension_settings ?? config.gtm)?.catalog === true; }
  catch { return false; }
}

export function gtmLocation(catalog: string, company?: string) {
  const params = new URLSearchParams({ catalog });
  if (company) params.set("company", company);
  return { pathname: "/gtm", search: `?${params}` };
}
