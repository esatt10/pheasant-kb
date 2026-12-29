import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import { App } from "./App";
import { bindCacheScope, createSharedCache } from "./api/cache";
import { askWho, changedWhileOpen, openAs, reloadIfAnotherPerson } from "./api/person";
import {
  adoptSignInSession,
  apiBase,
  getActiveKnowledgeBase,
  getApiToken,
  onApiAuthChanged,
  onApiAuthRequired,
  onKnowledgeBaseChanged,
} from "./api/client";
import "./styles.css";

adoptSignInSession();
const whoIsThis = () => askWho(`${apiBase()}/auth/me`, getApiToken());
const checkPerson = () => void changedWhileOpen(getApiToken(), whoIsThis);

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

const show = () => ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);

reloadIfAnotherPerson(getApiToken);
void openAs(getApiToken(), whoIsThis).finally(() => {
  show();
  onApiAuthChanged(() => getApiToken() && checkPerson());
  window.addEventListener("pheasant:local-auth-changed", checkPerson);
});
