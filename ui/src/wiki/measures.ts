export interface WikiMeasureData {
  enabled: boolean;
  pages?: number;
  sentences?: number;
  backed_share?: number | null;
  updates?: number;
  update_seconds_p95?: number | null;
  first_build_spent?: number;
  first_build_limit?: number;
  month_spent?: number;
  monthly_limit?: number;
}

export interface MeasureRow {
  label: string;
  value: string;
  goal?: string;
}

const dollars = (value: number | undefined) => `$${(value ?? 0).toFixed(2)}`;

function soon(seconds: number | null | undefined): string {
  if (seconds == null) return "No update yet";
  return seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

export function measureRows(told: WikiMeasureData): MeasureRow[] {
  const share = told.backed_share;
  return [
    { label: "Pages", value: (told.pages ?? 0).toLocaleString("en-US") },
    {
      label: "Sentences their documents back",
      value: share == null ? "Nothing written yet" : `${Math.floor(share * 1000) / 10}% of ${(told.sentences ?? 0).toLocaleString("en-US")}`,
      goal: "aim: 95%",
    },
    { label: "Page current after a sync", value: soon(told.update_seconds_p95), goal: "aim: 5 min, 19 of 20 times" },
    { label: "First build", value: `${dollars(told.first_build_spent)} of ${dollars(told.first_build_limit)}` },
    { label: "This month, whole workspace", value: `${dollars(told.month_spent)} of ${dollars(told.monthly_limit)}` },
  ];
}
