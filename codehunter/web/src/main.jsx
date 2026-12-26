import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/anybody/standard.css";
import "@fontsource-variable/recursive/mono.css";
import "./styles.css";
import { applyTheme, getTheme } from "./theme.js";
import App from "./App.jsx";

applyTheme(getTheme());                       // before the first paint of the page
createRoot(document.getElementById("root")).render(<StrictMode><App /></StrictMode>);
