// The value-check switches of the viewers: black and white, three values (notan) on
// the large picture, and a mid-grey surround (a dark surround makes values look lighter).
// The grid and the shelves use only the grey filter; three values are for one picture at a time.
// Squint blurs the pictures so only the big shapes and value masses show; it
// works everywhere and combines with the others (the blur comes first, then grey or three values).
import { squintView, useSquint, useValueView, valueView } from "../valueView";
import { SQUINT_LEVELS, SquintLevel as Level } from "../view";

export function ValueControls() {
  const v = useValueView();
  return (
    <div className="value-controls" role="group" aria-label="Value check">
      <button className={"btn ghost toggle" + (v.on ? " on" : "")} aria-pressed={v.on} onClick={() => valueView.toggle()} title="Black and white (V)">
        B&amp;W
      </button>
      <button
        className={"btn ghost toggle" + (v.on && v.notan ? " on" : "")}
        aria-pressed={v.on && v.notan}
        onClick={() => valueView.toggleNotan()}
        title="Three values: dark, middle and light only (N)"
      >
        3 values
      </button>
      <button className={"btn ghost toggle" + (v.stage === "mid" ? " on" : "")} aria-pressed={v.stage === "mid"} onClick={() => valueView.toggleStage()} title="Mid-grey background around the picture (G)">
        Grey back
      </button>
      <SquintControls />
    </div>
  );
}

/** The squint switch (Q) and, while it is on, its strength (Light, Medium, Strong; Shift+Q steps).
 * The grid's top bar has no room for the strength: there it sits beside the squint chip. */
export function SquintControls({ withLevel = true }: { withLevel?: boolean }) {
  const s = useSquint();
  return (
    <>
      <button
        className={"btn ghost toggle" + (s.on ? " on" : "")}
        aria-pressed={s.on}
        onClick={() => squintView.toggle()}
        title="Squint: blur the pictures so only big shapes and values show (Q)"
      >
        Squint
      </button>
      {withLevel && s.on && <SquintLevel />}
    </>
  );
}

/** The squint strength: a three-step slider with its name. */
export function SquintLevel() {
  const s = useSquint();
  const name = SQUINT_LEVELS[s.level].name;
  return (
    <label className="squint-level" title={`Squint strength: ${name} (Shift+Q for the next one)`}>
      <input
        type="range"
        min={1}
        max={3}
        step={1}
        value={s.level}
        onChange={(e) => squintView.setLevel(Number(e.target.value) as Level)}
        // after a drag or a click the keys go back to the pictures: the viewer, or the grid
        // (a slider reached with Tab keeps its arrows)
        onPointerUp={(e) => {
          const home = e.currentTarget.closest<HTMLElement>('[role="dialog"]') ?? document.getElementById("grid");
          if (home) home.focus({ preventScroll: true });
          else e.currentTarget.blur();
        }}
        aria-label="Squint strength"
        aria-valuetext={name}
      />
      <span className="squint-name" aria-hidden>
        {name}
      </span>
    </label>
  );
}

/** The value filters, drawn once for the whole page: luminance (Rec. 709 weights on linear light), and three values. */
export function ValueFilters() {
  const grey = "0.2126 0.7152 0.0722 0 0 0.2126 0.7152 0.0722 0 0 0.2126 0.7152 0.0722 0 0 0 0 0 1 0";
  // three steps by lightness: below L* 35 dark (L* 20), up to L* 65 middle (L* 50), above light (L* 85);
  // the table runs on linear light, in twelfths: 1/12 = L* 35, 4/12 = L* 65
  const d = "0.0299";
  const m = "0.1842";
  const l = "0.6676";
  const table = [d, m, m, m, l, l, l, l, l, l, l, l].join(" ");
  return (
    <svg className="svg-defs" aria-hidden="true" focusable="false" width="0" height="0">
      <filter id="vl-grey" colorInterpolationFilters="linearRGB" x="0" y="0" width="1" height="1">
        <feColorMatrix type="matrix" values={grey} />
      </filter>
      <filter id="vl-notan" colorInterpolationFilters="linearRGB" x="0" y="0" width="1" height="1">
        {/* a slight blur first: paper and canvas grain would break the three masses into dots */}
        <feGaussianBlur stdDeviation="1.5" edgeMode="duplicate" />
        <feColorMatrix type="matrix" values={grey} />
        <feComponentTransfer>
          <feFuncR type="discrete" tableValues={table} />
          <feFuncG type="discrete" tableValues={table} />
          <feFuncB type="discrete" tableValues={table} />
        </feComponentTransfer>
      </filter>
    </svg>
  );
}
