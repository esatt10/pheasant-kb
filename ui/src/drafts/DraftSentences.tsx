import type { KeyboardEvent } from "react";
import { STATE_LABELS, type DraftBlock, type DraftSection, type DraftSentence } from "./model";

interface Props {
  section: DraftSection;
  selected: string | null;
  onSelect: (sentence: string) => void;
}

function Sentence({ sentence, selected, onSelect, text }: { sentence: DraftSentence; selected: boolean; onSelect: () => void; text?: string }) {
  const label = STATE_LABELS[sentence.state];
  const press = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    onSelect();
  };
  return (
    <span
      role="button"
      tabIndex={0}
      className="draft-sentence"
      data-state={sentence.state}
      data-sentence={sentence.id}
      aria-pressed={selected}
      title={sentence.stale_note ?? label}
      onClick={onSelect}
      onKeyDown={press}
    >
      <span className="draft-sentence__text">{text ?? sentence.text}</span>
      {sentence.citations.map((n) => (
        <span key={n} className="draft-cite" data-cite={n}>
          {n}
        </span>
      ))}
      {sentence.state === "added" ? <span className="draft-added">{label}</span> : <span className="visually-hidden">, {label.toLowerCase()}</span>}
    </span>
  );
}

function Block({ block, selected, onSelect }: { block: DraftBlock } & Omit<Props, "section">) {
  const shown = (sentence: DraftSentence, text?: string) => (
    <Sentence key={sentence.id} sentence={sentence} text={text} selected={sentence.id === selected} onSelect={() => onSelect(sentence.id)} />
  );
  if (block.type === "table") {
    return (
      <div className="draft-table" tabIndex={0} role="region" aria-label="Table">
        <table>
          <thead>
            <tr>
              {(block.columns ?? []).map((column, at) => (
                <th key={at} scope="col">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.sentences.map((sentence) => (
              <tr key={sentence.id}>
                {(sentence.cells ?? [sentence.text]).map((cell, at) => (
                  <td key={at}>{at === 0 ? shown(sentence, cell) : cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  if (block.type === "list" || block.type === "steps") {
    const List = block.type === "steps" ? "ol" : "ul";
    return (
      <List className="draft-list">
        {block.sentences.map((sentence) => (
          <li key={sentence.id}>{shown(sentence)}</li>
        ))}
      </List>
    );
  }
  if (block.type === "code") {
    return <pre className="draft-code">{block.sentences.map((sentence) => shown(sentence))}</pre>;
  }
  return <p className="draft-paragraph">{block.sentences.flatMap((sentence) => [shown(sentence), " "])}</p>;
}

export function DraftSentences({ section, selected, onSelect }: Props) {
  return (
    <>
      {section.blocks.map((block, at) => (
        <Block key={block.sentences[0]?.id ?? at} block={block} selected={selected} onSelect={onSelect} />
      ))}
    </>
  );
}
