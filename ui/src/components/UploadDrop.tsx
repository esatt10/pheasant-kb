import { Button, TextInput } from "./form";
import { useRef, useState } from "react";
import { startUpload, useBackground } from "../state/background";
import { droppedFiles } from "./droppedFiles";

export function UploadDrop({
  onUploaded,
  sourceName = "uploads",
}: {
  onUploaded?: () => void;
  sourceName?: string;
}) {
  const [dragging, setDragging] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement>(null);
  const { transfers } = useBackground();
  const sending = transfers.filter((t) => t.source === sourceName && t.status === "uploading");

  const send = (list: FileList | File[] | null) => {
    const files = Array.from(list ?? []);
    if (files.length === 0) return;
    const started = startUpload(files, sourceName);
    setNote(
      started
        ? `Uploading ${files.length} file${files.length === 1 ? "" : "s"} in the background — progress is in the jobs tray. You can keep working.`
        : "Those files are already uploading.",
    );
    if (started) onUploaded?.();
  };

  return (
    <div className="upload" data-permission="sources.manage">
      <div
        className={`upload__zone${dragging ? " upload__zone--active" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          droppedFiles(event.dataTransfer)
            .then(send)
            .catch(() => send(event.dataTransfer.files));
        }}
        onClick={() => inputRef.current?.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") inputRef.current?.click();
        }}
      >
        <TextInput plain
          ref={inputRef}
          aria-label="Choose files to upload"
          type="file"
          multiple
          hidden
          onChange={(event) => {
            send(event.target.files);
            event.target.value = "";
          }}
        />
        <TextInput plain
          ref={folderRef}
          aria-label="Choose a folder to upload"
          type="file"
          multiple
          hidden
          {...{ webkitdirectory: "", directory: "" }}
          onChange={(event) => {
            send(event.target.files);
            event.target.value = "";
          }}
        />
        <strong>
          {sending.length > 0
            ? `Uploading ${sending.reduce((n, t) => n + t.names.length, 0)} file(s)… drop more any time`
            : "Drop files, folders, or ZIP or tar archives here"}
        </strong>
        <span className="muted small">
          Markdown, PDF, Office, images, audio, code, configs, or a ZIP or tar
          archive (.tar, .tar.gz, .tgz, .tar.bz2, .tar.xz) holding any mix of them in
          folders — or click to choose. Archive members are indexed separately in{" "}
          <code>{sourceName}</code>. A folder keeps its
          structure, so an Open Knowledge Format bundle is recognised.
        </span>
        <Button size="small"
          type="button" className="upload__folder"
          onClick={(event) => {
            event.stopPropagation();
            folderRef.current?.click();
          }}
        >
          Choose a folder
        </Button>
      </div>

      {note ? (
        <div className="banner" role="status" style={{ marginBottom: 0 }}>
          {note}
        </div>
      ) : null}
    </div>
  );
}
