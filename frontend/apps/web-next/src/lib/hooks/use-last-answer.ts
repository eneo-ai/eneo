import { useState } from "react";

/**
 * The last answer about a list whose pages have numbers, for its pager: how many
 * pages there are. `list` is what that depends on: the filters, not the order or
 * the page. A page that loads, or cannot be read, leaves what was known, so the
 * pager stays. The rows of another list, in view while this one loads
 * (`keepPreviousData`), say nothing about it.
 */
export function useLastAnswer<T>(
  list: unknown,
  { data, isPlaceholderData }: { data: T | undefined; isPlaceholderData: boolean }
): T | undefined {
  const key = JSON.stringify(list);
  const [kept, setKept] = useState<{ key: string; answer: T | undefined }>();
  const known = kept?.key === key ? kept.answer : undefined;
  const answer = isPlaceholderData ? known : (data ?? known);
  if (kept?.key !== key || kept.answer !== answer) setKept({ key, answer });
  return answer;
}
