import type { GtmCompanyProfile } from "./types";

export function companyScript(profile: GtmCompanyProfile): string {
  const said = Object.values(profile.fields).map((field) => field?.detail?.summary?.trim() ?? "");
  const lines = [...new Set(said.filter(Boolean))];
  return lines.length ? [`${profile.company}.`, ...lines].join("\n\n") : "";
}
