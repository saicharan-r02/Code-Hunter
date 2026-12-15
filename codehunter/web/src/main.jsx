import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/bricolage-grotesque/standard.css";
import "@fontsource-variable/spline-sans-mono";
import "./styles.css";
import { applyTheme, getTheme } from "./theme.js";
import App from "./App.jsx";

applyTheme(getTheme());                       // before the first paint of the page
createRoot(document.getElementById("root")).render(<StrictMode><App /></StrictMode>);
