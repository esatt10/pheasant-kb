export function builderFolderLink(knowledgeBase: string, source: string, folder: string): string {
  return `/builder?${new URLSearchParams({ kb: knowledgeBase, source, folder }).toString()}`;
}
