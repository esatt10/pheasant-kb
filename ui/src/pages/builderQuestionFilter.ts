export type BuilderQuestionRow = { question: string; minimal_answer?: string };
export function filterBuilderQuestions<T extends BuilderQuestionRow>(rows: T[], query: string): T[] {
  const needle = query.trim().toLocaleLowerCase();
  return needle ? rows.filter(row => `${row.question} ${row.minimal_answer ?? ""}`.toLocaleLowerCase().includes(needle)) : rows;
}
