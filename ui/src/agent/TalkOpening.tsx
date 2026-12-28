import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "../components/form";
import { preparedApi } from "../watches/api";
import "./agent.css";

const TRY = ["What can you do?", "Most used sources"];

export function TalkOpening({ onSay }: { onSay: (text: string) => void }) {
  const mine = useQuery({ queryKey: ["prepared"], queryFn: preparedApi.view, refetchInterval: 30_000 });
  const ready = mine.data?.ready.length ?? 0;
  return (
    <div className="talk__choices talk__choices--open" role="group" aria-label="You can also say">
      {ready ? <Button size="small" variant="primary" onClick={() => onSay("What's ready?")}>{ready === 1 ? "Something is ready for you" : `${ready} things are ready for you`}</Button> : null}
      {TRY.map((said) => <Button key={said} size="small" onClick={() => onSay(said)}>{said}</Button>)}
      <Link className="btn btn--small" to="/agent">Work in all knowledge bases</Link>
    </div>
  );
}
