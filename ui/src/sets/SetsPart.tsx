import { Link } from "react-router-dom";
import { Button } from "../components/form";
import { SetCard } from "./SetCard";
import { runWords, type ActionSet } from "./model";

const SHOWN = 6;

export function SetsPart({ sets, onSay }: { sets: ActionSet[]; onSay: (text: string) => void }) {
  return (
    <>
      <ul className="setcards">
        {sets.slice(0, SHOWN).map((held) => (
          <SetCard key={held.id} held={held}>
            <Button size="small" variant="primary" disabled={Boolean(held.problem)} onClick={() => onSay(runWords(held))}>Run</Button>
          </SetCard>
        ))}
      </ul>
      <p className="talk__link"><Link to="/agent?view=sets">{sets.length > SHOWN ? `See all ${sets.length}, edit and share` : "Edit and share your sets"}</Link></p>
    </>
  );
}
