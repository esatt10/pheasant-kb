import { Button } from "../components/form";

export function MoreButton({ open, label, onToggle }: { open: boolean; label: string; onToggle: (open: boolean) => void }) {
  return (
    <Button
      variant="ghost"
      size="small"
      className="browser-more"
      aria-label={label}
      aria-expanded={open}
      title={label}
      onClick={() => onToggle(!open)}
    >
      ⋯
    </Button>
  );
}
