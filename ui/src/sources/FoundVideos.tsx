import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { media, type VideoOffer } from "../api/media";
import { offerSays } from "../browser/moments";
import { Button, Checkbox } from "../components/form";

export function FoundVideos() {
  const queries = useQueryClient();
  const [picked, setPicked] = useState<string[]>([]);
  const found = useQuery({ queryKey: ["found-videos"], queryFn: media.found, staleTime: 30_000, retry: false });
  const answer = useMutation({
    mutationFn: ({ urls, dismiss }: { urls: string[]; dismiss: boolean }) => media.takeFound(urls, dismiss),
    onSuccess: () => {
      setPicked([]);
      void queries.invalidateQueries({ queryKey: ["sources"] });
      return queries.invalidateQueries({ queryKey: ["found-videos"] });
    },
  });
  const videos = found.data?.videos ?? [];
  const unreached = found.data?.unreached ?? [];
  if (!videos.length && !unreached.length) return null;
  const chosen = picked.filter((url) => videos.some((one) => one.url === url));
  return (
    <section className="section" aria-label="Videos found in web pages">
      <h2 className="section__title">Videos found in web pages</h2>
      <p className="muted small">None of these is read until you add it.</p>
      <ul className="settings-list">
        {videos.map((one) => (
          <li key={one.url} className="settings-list__row">
            <Checkbox
              label={one.title || one.url}
              checked={chosen.includes(one.url)}
              onChange={(event) => setPicked(event.target.checked ? [...chosen, one.url] : chosen.filter((url) => url !== one.url))}
            />
            <Told one={one} />
          </li>
        ))}
        {unreached.map((one) => (
          <li key={one.url} className="settings-list__row"><Told one={one} /></li>
        ))}
      </ul>
      {videos.length ? (
        <div className="settings-list__side" data-permission="sources.manage">
          <Button variant="primary" size="small" disabled={!chosen.length || answer.isPending} onClick={() => answer.mutate({ urls: chosen, dismiss: false })}>
            Add {chosen.length || ""} {chosen.length === 1 ? "video" : "videos"}
          </Button>
          <Button size="small" disabled={!chosen.length || answer.isPending} onClick={() => answer.mutate({ urls: chosen, dismiss: true })}>Leave out</Button>
        </div>
      ) : null}
      {answer.isError ? <p className="error small" role="alert">{(answer.error as Error).message}</p> : null}
    </section>
  );
}

function Told({ one }: { one: VideoOffer }) {
  return (
    <div className="small">
      <p className="muted">{offerSays(one)}</p>
      {one.pages?.length ? (
        <p className="muted">
          On {one.pages.map((page, index) => (
            <span key={page.document}>{index ? ", " : ""}<a href={page.url} target="_blank" rel="noopener noreferrer">{page.title}</a></span>
          ))}
        </p>
      ) : null}
    </div>
  );
}
