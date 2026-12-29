import { createPortal } from "react-dom";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { Button } from "../components/form";

export function WorkflowDialog({ selected, onSelect, onClose }: { selected: string | null; onSelect: (name: string | null) => void; onClose: () => void }) {
  return createPortal(
    <div className="modal-scrim" onClick={onClose}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="How questions are answered" onClick={(event) => event.stopPropagation()}>
        <header className="modal__header">
          <h2>How questions are answered</h2>
          <Button variant="icon" onClick={onClose} aria-label="Close">✕</Button>
        </header>
        <WorkflowPanel selected={selected} onSelect={onSelect} />
        <div className="modal__footer"><Button variant="primary" onClick={onClose}>Done</Button></div>
      </div>
    </div>,
    document.body,
  );
}
