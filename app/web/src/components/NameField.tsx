// A folder's name in the library, with the names in use as suggestions. A plain text
// field: typing shows the names that fit, ↓ or the arrow shows all of them; Enter takes the marked
// one, Esc closes the list only.
import { useEffect, useId, useRef, useState } from "react";
import { fold } from "../labels";

type Props = {
  value: string;
  onChange: (v: string) => void;
  names: string[];
  label: string;
  problem?: string | null; // why this name cannot be used
  up?: boolean; // the list opens above the field
  onEnter?: () => void; // Enter while the list is closed
};

export function NameField({ value, onChange, names, label, problem = null, up = false, onEnter }: Props) {
  const [open, setOpen] = useState<"" | "all" | "fit">("");
  const [active, setActive] = useState(-1); // the name Enter takes
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const id = useId();
  const typed = fold(value.trim());
  const begins = (n: string) => +fold(n).startsWith(typed);
  const fits = () => names.filter((n) => fold(n).includes(typed) && fold(n) !== typed).sort((a, b) => begins(b) - begins(a));
  const shown = open === "all" ? names : open === "fit" && typed ? fits() : [];

  // a list at the edge of the panel is scrolled into view, and so is the marked name in it
  useEffect(() => {
    if (shown.length) list.current?.scrollIntoView({ block: "nearest" });
  }, [shown.length]);
  useEffect(() => {
    if (active >= 0) list.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const showAll = () => {
    setOpen("all");
    setActive(names.findIndex((n) => fold(n) === typed));
  };
  const take = (n: string) => {
    onChange(n);
    setOpen("");
  };
  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!names.length) return;
      e.preventDefault();
      if (!shown.length) return showAll();
      setActive((a) => (e.key === "ArrowDown" ? (a + 1) % shown.length : a <= 0 ? shown.length - 1 : a - 1));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (shown.length && active >= 0) take(shown[active]);
      else if (shown.length) setOpen("");
      else onEnter?.();
    } else if (e.key === "Escape" && shown.length) {
      e.preventDefault();
      e.stopPropagation(); // the panel or dialog around it stays
      setOpen("");
    }
  };

  return (
    <div className="name-field">
      <div className="name-field-row">
        <input
          ref={input}
          type="text"
          role="combobox"
          spellCheck={false}
          autoComplete="off"
          value={value}
          aria-label={label}
          aria-autocomplete="list"
          aria-expanded={shown.length > 0}
          aria-controls={id}
          aria-activedescendant={shown.length && active >= 0 ? `${id}-${active}` : undefined}
          aria-invalid={!!problem}
          aria-describedby={problem ? `${id}-why` : undefined}
          onChange={(e) => {
            onChange(e.target.value);
            setOpen("fit");
            setActive(-1);
          }}
          onBlur={() => setOpen("")}
          onKeyDown={onKey}
        />
        {names.length > 0 && (
          <button
            type="button"
            className="name-field-all"
            tabIndex={-1} // ↓ in the field does the same
            aria-label="Show the names in use"
            title="Show the names in use"
            onPointerDown={(e) => {
              e.preventDefault(); // the field keeps (or takes) the focus
              input.current?.focus();
              if (shown.length) setOpen("");
              else showAll();
            }}
          >
            ▾
          </button>
        )}
      </div>
      {shown.length > 0 && (
        <ul className={"tag-options name-list" + (up ? " up" : "")} role="listbox" id={id} aria-label="Names in use" ref={list}>
          {shown.map((n, i) => (
            <li
              key={n}
              id={`${id}-${i}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? "on" : undefined}
              title={n}
              onPointerDown={(e) => {
                e.preventDefault();
                take(n);
              }}
              onPointerEnter={() => setActive(i)}
            >
              <span className="tag-option-value">{n}</span>
            </li>
          ))}
        </ul>
      )}
      {problem && (
        <p className="small error name-why" id={`${id}-why`} role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
