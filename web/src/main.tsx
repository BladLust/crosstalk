import React from "react";
import ReactDOM from "react-dom/client";
import "katex/dist/katex.min.css";
import { App } from "./App";
import "./styles.css";

const MarkdownPage = React.lazy(() => import("./MarkdownPage"));
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    {location.pathname === "/markdown" ? (
      <React.Suspense fallback="正在加载 Markdown…"><MarkdownPage /></React.Suspense>
    ) : <App />}
  </React.StrictMode>
);
