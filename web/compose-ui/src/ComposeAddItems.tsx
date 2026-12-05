/**
 * The ONE list of things a "+" in the composer can add (R26), and the one
 * component that renders them — the viewing room's tab strip and the
 * Cleanroom's drawer open the same menu, with the same words, in the same
 * order, keyboard-driven the same way (the app supplies only the test ids, so
 * each app's journeys can name the item they click).
 *
 * The names are the UI's vocabulary (R27): a View, a Query, and a Query built
 * from a pasted Library. The spec's words (ViewDefinition, SQLView, SQLQuery)
 * never appear.
 */

export type ComposeAddKind = "view" | "query" | "library";

export interface ComposeAddChoice {
  kind: ComposeAddKind;
  label: string;
  /** A second line saying what the choice does, when it needs one. */
  hint?: string;
}

/** The three choices, in the order both apps show them. */
export const COMPOSE_ADD_CHOICES: ReadonlyArray<ComposeAddChoice> = [
  { kind: "view", label: "View…" },
  { kind: "query", label: "Query…", hint: "over the Views and Queries it depends on" },
  { kind: "library", label: "Add Query from Library…", hint: "a new Query, opened on its JSON — paste the Library there" },
];

/**
 * The three menu items. The caller owns the open state: it hands the menu's
 * close (chosen = the menu goes and focus returns to its anchor), the test ids,
 * and the ref the first item gets (the anchor hook focuses it on open).
 *
 * `kinds` narrows the list without forking it (the CQL Cleanroom's "+" adds
 * Views and Queries only — its imports live behind the drawer's own caret,
 * owner batch 2 2026-12-04; the viewing room still shows all three).
 */
export function ComposeAddItems({
  ids,
  itemClassName,
  hintClassName,
  firstItemRef,
  disabled = false,
  kinds,
  onChoose,
}: {
  /** A test id per kind, e.g. `{ view: "compose-add-view", … }`. */
  ids: Record<ComposeAddKind, string>;
  itemClassName: string;
  hintClassName: string;
  firstItemRef?: React.Ref<HTMLButtonElement>;
  disabled?: boolean;
  /** The choices to render, in `COMPOSE_ADD_CHOICES` order (default: all of them). */
  kinds?: ReadonlyArray<ComposeAddKind>;
  onChoose: (kind: ComposeAddKind) => void;
}) {
  const shown = COMPOSE_ADD_CHOICES.filter((choice) => !kinds || kinds.includes(choice.kind));
  return (
    <>
      {shown.map((choice, i) => (
        <button
          key={choice.kind}
          type="button"
          role="menuitem"
          className={itemClassName}
          onClick={() => onChoose(choice.kind)}
          data-testid={ids[choice.kind]}
          disabled={disabled}
          ref={i === 0 ? firstItemRef : undefined}
        >
          {choice.label}
          {choice.hint ? <span className={hintClassName}>{choice.hint}</span> : null}
        </button>
      ))}
    </>
  );
}
