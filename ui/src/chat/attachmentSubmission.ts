/** Keep the KB selected when a file read starts, even if it changes while reading. */
export async function submitAttachments<T>(
  files: File[],
  knowledgeBase: string,
  encode: (file: File) => Promise<string>,
  submit: (documents: { relative_path: string; text: string }[], knowledgeBase: string) => Promise<T>,
): Promise<T> {
  const documents = await Promise.all(files.map(async (file) => ({
    relative_path: (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name,
    text: await encode(file),
  })));
  return submit(documents, knowledgeBase);
}
