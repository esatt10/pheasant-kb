import { Button, TextInput } from "../components/form";
import { useRef } from "react";

export function AttachButton({
  onFiles,
  label = "Add files",
  disabled = false,
  permission,
  busy = false,
}: {
  onFiles: (files: File[]) => void;
  label?: string;
  disabled?: boolean;
  permission?: string;
  busy?: boolean;
}) {
  const files = useRef<HTMLInputElement>(null);
  const take = (list: FileList | null) => {
    const chosen = Array.from(list ?? []);
    if (chosen.length) onFiles(chosen);
    if (files.current) files.current.value = "";
  };
  return (
    <>
      <TextInput plain ref={files} type="file" multiple hidden aria-hidden="true" tabIndex={-1}
        onChange={(event) => take(event.target.files)} data-testid="composer-attach-input" />
      <Button variant="plain"
        type="button"
        className={`composer__attach${busy ? " composer__attach--busy" : ""}`}
        onClick={() => files.current?.click()}
        disabled={disabled}
        aria-label={label}
        title={`${label} (documents, images, audio, notebooks, archives…)`}
        data-permission={permission}
      >
        +
      </Button>
    </>
  );
}
