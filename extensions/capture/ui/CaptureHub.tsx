import { useQuery } from "@tanstack/react-query";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { Button } from "@pheasant/ui/components/form";
import { AgentResearchPage } from "./AgentResearchPage";
import { captureApi } from "./api";
import { CapturesPage } from "./CapturesPage";
import { GetStarted, UnreadNotes } from "./GetStarted";
import { HistoryTab } from "./history/HistoryTab";
import { HUB_TABS, hubTab } from "./model";
import { TrailPage } from "./TrailPage";

export function CaptureHub() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const capture = params.get("capture");
  const tab = hubTab(pathname, capture);
  const guide = useQuery({ queryKey: ["capture-guide"], queryFn: captureApi.guide, retry: false });
  const signedOut = guide.data?.signed_in === false;
  return (
    <div className="page capture-hub">
      <div className="page__header">
        <h1>Captures and research</h1>
        <div className="segmented" role="tablist" aria-label="Captures and research">
          {HUB_TABS.map((entry) => (
            <Button
              key={entry.id}
              variant="plain"
              role="tab"
              id={`capture-tab-${entry.id}`}
              aria-selected={tab === entry.id}
              aria-controls="capture-tab-panel"
              className="segmented__item"
              onClick={() => navigate(entry.to)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
      </div>
      {guide.data && tab !== "history" ? <GetStarted guide={guide.data} tab={tab} /> : null}
      <div role="tabpanel" id="capture-tab-panel" aria-labelledby={`capture-tab-${tab}`}>
        {signedOut ? null : (
          <>
            {tab === "captures" ? <CapturesPage focus={capture} /> : null}
            {tab === "trail" ? <TrailPage /> : null}
            {tab === "agents" ? <AgentResearchPage /> : null}
            {tab === "history" ? <HistoryTab /> : null}
          </>
        )}
        {tab === "captures" && guide.data ? <UnreadNotes groups={guide.data.unread_pages} /> : null}
      </div>
    </div>
  );
}
