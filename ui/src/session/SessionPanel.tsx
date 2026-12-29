import { Suspense, lazy, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { AssistantStatus, ModelRoutingPolicy } from "../api/types";
import { Button } from "../components/form";
import { useLiveSources } from "../sources/LiveSources";
import { AsOfRow, KnowledgeBaseRow, NarrowRows, SessionLinks, SessionRows } from "./SessionRows";
import { SettingsSheet } from "./SettingsSheet";
import { WorkflowDialog } from "./WorkflowDialog";
import { own, rowOf, valueOf } from "./settingsModel";
import type { HeldSettings, Place } from "./useSessionSettings";

const ModelRoutingSettings = lazy(() => import("../chat/ModelRoutingSettings").then((module) => ({ default: module.ModelRoutingSettings })));

interface Shared {
  settings: HeldSettings;
  routing: ModelRoutingPolicy | null;
  onRouting: (routing: ModelRoutingPolicy | null) => void;
  status: AssistantStatus | undefined;
  onConnectModel: () => void;
}

export function ModelControl({ settings, routing, onRouting, status, onConnectModel }: Shared) {
  const catalog = useQuery({ queryKey: ["models"], queryFn: api.models, staleTime: 60_000 });
  const locked = rowOf(settings.held, "model")?.locked;
  if (status && !status.ready) {
    return <Button variant="plain" className="settings-chip" onClick={onConnectModel} title="No model connected — answers are extracted passages, not synthesis.">Connect a model</Button>;
  }
  if (!catalog.data?.selectable || !catalog.data.chat.some((model) => model.id !== "configured")) return null;
  if (locked) return <span className="composer__note">Model: {valueOf(settings.held, "model") ?? "automatic"}, locked by an Admin</span>;
  return (
    <Suspense fallback={null}>
      <ModelRoutingSettings
        catalog={catalog.data}
        value={routing}
        onChange={(next) => {
          onRouting(next);
          const one = next?.mode === "custom" && next.models.length === 1 ? next.models[0] : null;
          if (one !== own(settings.held, "model")) settings.set({ model: one });
        }}
        decisionModel={own(settings.held, "decision_model")}
        onDecisionModel={(id) => settings.set({ decision_model: id })}
      />
    </Suspense>
  );
}

export function SessionPanel({
  place,
  open,
  onOpen,
  compact,
  chip,
  top,
  children,
  ...shared
}: Shared & {
  place: Place;
  open: boolean;
  onOpen: (open: boolean) => void;
  compact: boolean;
  chip: string | null;
  top?: ReactNode;
  children?: ReactNode;
}) {
  const { settings, status, onConnectModel } = shared;
  const live = useLiveSources();
  const [choosing, setChoosing] = useState(false);
  const workflow = valueOf(settings.held, "workflow");
  const leave = (then: () => void) => {
    onOpen(false);
    then();
  };
  const extractive = status ? !status.ready : false;
  return (
    <>
      <SettingsSheet open={open} onOpen={onOpen} compact={compact} chip={chip}>
        {top}
        <SessionRows {...settings} hasLive={Boolean(live.data?.enabled && live.data.sources.length)} />
        <AsOfRow {...settings} />
        {extractive ? (
          <span className="composer__note">No model connected — answers are extracted passages, not synthesis.</span>
        ) : status?.credential_source === "session" ? (
          <span>Using {status.session?.provider} · key held for this session only</span>
        ) : status?.credential_source === "environment" ? (
          <span>Using {status.configured_provider} from the server environment</span>
        ) : null}
        <div className="answer-settings__row">
          {compact && !extractive ? <ModelControl {...shared} /> : null}
          <Button size="small" disabled={rowOf(settings.held, "workflow")?.locked} onClick={() => leave(() => setChoosing(true))} title="Choose how questions are answered">
            Workflow: {workflow ?? "automatic"}
          </Button>
          {compact || !extractive ? (
            <Button size="small" onClick={() => leave(onConnectModel)} title="Connect an LLM to synthesize answers">
              {status?.ready ? "Model key" : "Connect a model"}
            </Button>
          ) : null}
          {children}
        </div>
        <KnowledgeBaseRow {...settings} everything={place === "agent"} />
        {place === "agent" ? <NarrowRows {...settings} /> : null}
        <SessionLinks held={settings.held} />
      </SettingsSheet>
      {choosing ? <WorkflowDialog selected={workflow} onSelect={(name) => settings.set({ workflow: name })} onClose={() => setChoosing(false)} /> : null}
    </>
  );
}
