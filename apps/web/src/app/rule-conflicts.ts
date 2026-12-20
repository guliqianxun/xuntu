import { createContext, useContext, type ComponentType } from 'react';
import type { RuleConflict } from './library-contract';

export type RuleConflictsProps = {
  conflicts: RuleConflict[];
  version: number;
  onTaken: () => void;
};

/**
 * How settings show the rule tables a backup import or a sync left differing. The view belongs to
 * custom fields (library/custom-fields/RuleDiff); main.tsx hands it in, so settings never import
 * the library.
 */
export const RuleConflictsView = createContext<ComponentType<RuleConflictsProps>>(() => null);

export const useRuleConflictsView = () => useContext(RuleConflictsView);
