import { Checkbox } from "../components/form";
import { useAim } from "./aim";
import { localName } from "./workspaceModel";
import { keyOf } from "./pageModel";
import { popup, useOpenItem, usePageState, usePopupOpen } from "./pageStore";

export { useOpenItem, useSelectedItems } from "./pageStore";

export function itemMark(kind: string, id: string): { "data-item": string } {
  return { "data-item": keyOf({ kind, id: kind === "source" ? localName(id) : id }) };
}

export function OpenItem({ kind, id, name }: { kind: string; id: string | null | undefined; name?: string }) {
  useOpenItem(kind, id, name);
  return null;
}

export function PickItem({ kind, id, name }: { kind: string; id: string; name: string }) {
  const open = usePopupOpen();
  const { scope } = useAim();
  return open && scope !== "workspace" ? <PickBox kind={kind} id={id} name={name} /> : null;
}

function PickBox({ kind, id, name }: { kind: string; id: string; name: string }) {
  const { picked } = usePageState();
  const key = keyOf({ kind, id });
  return (
    <Checkbox
      className="pickitem"
      label={<span className="visually-hidden">Pick {name} for the agent</span>}
      checked={picked.some((one) => keyOf(one) === key)}
      onChange={(event) => popup.pick({ kind, id, name }, event.target.checked)}
    />
  );
}
