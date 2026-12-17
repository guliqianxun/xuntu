import type { CollectionOption } from '../library/library-state';

/** The categories to take along. Each is named on its own, so a branch can be left behind. */
export type CarrySelection = { ids: ReadonlySet<string>; unfiled: boolean };

const branchOf = (options: readonly CollectionOption[], id: string) =>
  options.filter((item) => item.id === id || item.ancestors.includes(id)).map((item) => item.id);

/** Whether a category is taken with all its branches, with some of them, or not at all. */
export function branchState(
  options: readonly CollectionOption[],
  ids: ReadonlySet<string>,
  id: string,
): 'all' | 'some' | 'none' {
  const branch = branchOf(options, id);
  const taken = branch.filter((item) => ids.has(item)).length;
  return taken === branch.length ? 'all' : taken ? 'some' : 'none';
}

/** Ticking a category takes its whole branch; ticking a fully taken one drops it all. */
export function toggleBranch(
  options: readonly CollectionOption[],
  ids: ReadonlySet<string>,
  id: string,
): Set<string> {
  const next = new Set(ids);
  const drop = branchState(options, ids, id) === 'all';
  for (const item of branchOf(options, id)) {
    if (drop) next.delete(item);
    else next.add(item);
  }
  return next;
}

export function selectionParams({ ids, unfiled }: CarrySelection): URLSearchParams {
  const params = new URLSearchParams([...ids].map((id) => ['collection_id', id]));
  if (unfiled) params.set('unfiled', 'true');
  return params;
}

const KEY = 'xuntu:carry:v1';

/** The last selection taken, for the next round trip. */
export function readCarrySelection(
  storage: () => Pick<Storage, 'getItem'> = () => localStorage,
): CarrySelection {
  try {
    const value = JSON.parse(storage().getItem(KEY) || 'null');
    const ids = Array.isArray(value?.ids) ? value.ids : [];
    return {
      ids: new Set<string>(ids.filter((id: unknown) => typeof id === 'string')),
      unfiled: value?.unfiled === true,
    };
  } catch {
    return { ids: new Set(), unfiled: false };
  }
}

export function saveCarrySelection(
  { ids, unfiled }: CarrySelection,
  storage: () => Pick<Storage, 'setItem'> = () => localStorage,
) {
  try {
    storage().setItem(KEY, JSON.stringify({ ids: [...ids], unfiled }));
  } catch {
    // Not remembered (private mode, quota): the next round starts from nothing ticked.
  }
}
