/**
 * The dependency picker's window (Amendment 6, R15): a Query with many
 * dependencies lists at most PICKER_CAP nodes and one final row that says
 * how many more there are ("+N more"). The row expands the rest on click or
 * Enter; nothing is ever dropped or renamed, so every option keeps its
 * accessible name. Pure: both apps' composers call it with their already
 * filtered candidate list.
 */

export const PICKER_CAP = 8;

export interface PickerWindow<T> {
  /** The options on stage now (at most PICKER_CAP unless expanded). */
  shown: ReadonlyArray<T>;
  /** How many options the "+N more" row stands for (0: none, the row is not rendered). */
  hiddenCount: number;
}

export function windowPicker<T>(candidates: ReadonlyArray<T>, expanded: boolean): PickerWindow<T> {
  if (expanded || candidates.length <= PICKER_CAP) return { shown: candidates, hiddenCount: 0 };
  return { shown: candidates.slice(0, PICKER_CAP), hiddenCount: candidates.length - PICKER_CAP };
}

/** The row's text and accessible name. */
export const moreLabel = (hiddenCount: number): string => `+${hiddenCount} more`;
