// A sentence that may hold the path of a folder: a long path goes on in the next line only after a
// backslash, so no name is cut in the middle.
import { Fragment } from "react";

export function PathText({ text }: { text: string }) {
  return text.split(/(?<=\\)/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}
