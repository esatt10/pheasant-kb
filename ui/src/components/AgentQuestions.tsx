import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { agents, type AgentQuestion } from "../api/agents";
import { Button, TextInput } from "./form";

export function AgentQuestions({
  questions,
  onAskAgain,
}: {
  questions: AgentQuestion[];
  onAskAgain?: () => void;
}) {
  return (
    <div className="msg__conflicts" role="note" aria-label="Questions from other agents">
      {questions.map((question) => (
        <One key={question.id} question={question} onAskAgain={onAskAgain} />
      ))}
    </div>
  );
}

function One({ question, onAskAgain }: { question: AgentQuestion; onAskAgain?: () => void }) {
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const signIn = question.kind === "auth_required";
  const reply = useMutation({
    mutationFn: () => agents.answer(question.id, signIn && !text.trim() ? "done" : text.trim()),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["agents"] }),
  });
  return (
    <div className="msg__conflict" data-testid="agent-question">
      <p className="small">
        <strong>{signIn ? `${question.agent} needs you to sign in` : `${question.agent} asks`}</strong>:{" "}
        {question.question}
      </p>
      {reply.isSuccess ? (
        <>
          <p className="small">{reply.data.answer}</p>
          {onAskAgain ? (
            <Button size="small" onClick={onAskAgain}>
              Ask again with this reply
            </Button>
          ) : null}
        </>
      ) : (
        <form
          className="button-row"
          onSubmit={(event) => {
            event.preventDefault();
            reply.mutate();
          }}
        >
          {signIn ? (
            <span className="muted small">Sign in with the agent, then continue. Never type a password here.</span>
          ) : (
            <TextInput
              aria-label={`Your answer to ${question.agent}`}
              value={text}
              onChange={(event) => setText(event.target.value)}
            />
          )}
          <Button type="submit" size="small" disabled={reply.isPending || (!signIn && !text.trim())}>
            {reply.isPending ? "Sending…" : signIn ? "I have signed in" : "Reply"}
          </Button>
        </form>
      )}
      {reply.isError ? <p className="small banner banner--warn">{(reply.error as Error).message}</p> : null}
    </div>
  );
}
