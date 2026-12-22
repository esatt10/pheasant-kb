import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import { App } from "./App";
import { bindCacheScope, createSharedCache } from "./api/cache";
import {
  adoptSignInSession,
  getActiveKnowledgeBase,
  onApiAuthChanged,
  onApiAuthRequired,
  onKnowledgeBaseChanged,
} from "./api/client";
import "./styles.css";

adoptSignInSession();

const queryClient = createSharedCache();
bindCacheScope(queryClient, {
  knowledgeBase: getActiveKnowledgeBase,
  onKnowledgeBase: onKnowledgeBaseChanged,
  onPerson: (listener) => {
    const stop = onApiAuthChanged(listener);
    window.addEventListener("pheasant:local-auth-changed", listener);
    return () => {
      stop();
      window.removeEventListener("pheasant:local-auth-changed", listener);
    };
  },
  onSignedOut: onApiAuthRequired,
});

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
