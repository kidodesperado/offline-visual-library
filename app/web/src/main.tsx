import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { Root } from "./components/LibraryState";
import { prefs } from "./prefs";
import "./app.css";

const show = () => {
  document.documentElement.dataset.theme = prefs.getItem("vl.theme") || "dark"; // before the first paint
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <Root />
    </StrictMode>,
  );
};

// The view settings live in the library (prefs.ts). This browser's copy of them is there at once;
// only the very first time (another PC, another port) the page waits a moment for the library's.
const came = prefs.load();
if (prefs.known()) show();
else void Promise.race([came, new Promise((ok) => window.setTimeout(ok, 600))]).then(show);
