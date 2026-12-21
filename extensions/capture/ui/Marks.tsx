import { Button } from "@pheasant/ui/components/form";
import { markChange, privacyLabel } from "./model";

export function PrivacyMark({
  isPrivate,
  pending = false,
  onChange,
}: {
  isPrivate: boolean;
  pending?: boolean;
  onChange: (isPrivate: boolean) => void;
}) {
  const change = markChange(isPrivate);
  return (
    <span className="capture-mark">
      <span className="pill" title={privacyLabel(isPrivate)}>
        {isPrivate ? "Private" : "Shared"}
      </span>
      <Button size="small" variant="ghost" pending={pending} onClick={() => onChange(change.private)}>
        {change.label}
      </Button>
    </span>
  );
}
