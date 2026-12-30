import { useQuery } from "@tanstack/react-query";
import { media } from "../api/media";
import { Button } from "../components/form";
import { useSession } from "../state/session";
import { clock, videoFile } from "./moments";
import { useViewerKnowledgeBase } from "./viewerScope";

export function PageVideos({ document }: { document: string }) {
  const base = useViewerKnowledgeBase();
  const { dispatch } = useSession();
  const record = useQuery({
    queryKey: ["media-record", document, base ?? ""],
    queryFn: () => media.record(document, base),
    retry: false,
  });
  const videos = record.data?.videos ?? [];
  if (!videos.length) return null;
  return (
    <details className="usedby small">
      <summary>{videos.length === 1 ? "1 video or sound on this page" : `${videos.length} videos and sounds on this page`}</summary>
      <ul>
        {videos.map((video) => {
          const name = [video.title || video.url, video.duration_ms ? clock(video.duration_ms) : ""].filter(Boolean).join(", ");
          const file = video.document ? videoFile(video.document) : null;
          return (
            <li key={video.url}>
              {file ? (
                <Button variant="ghost" size="small" onClick={() => dispatch({ type: "open-file", file })}>{name}</Button>
              ) : (
                <><a href={video.url} target="_blank" rel="noopener noreferrer">{name}</a> <span className="muted">{video.state === "unreached" ? "the player could not be reached" : "not read"}</span></>
              )}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
