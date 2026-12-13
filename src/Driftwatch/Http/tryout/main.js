import { createAuth0Client } from "https://cdn.jsdelivr.net/npm/@auth0/auth0-spa-js@2.1.3/+esm";

const form = document.querySelector("#scan-form");
const input = document.querySelector("#repo-url");
const button = document.querySelector("#scan-button");
const status = document.querySelector("#status");
const results = document.querySelector("#results");
const authBar = document.querySelector("#auth-bar");
const authUser = document.querySelector("#auth-user");
const loginButton = document.querySelector("#login-button");
const logoutButton = document.querySelector("#logout-button");

/** @type {import("@auth0/auth0-spa-js").Auth0Client | null} */
let auth0Client = null;
let authRequired = false;
let authAudience = "";

form.addEventListener("submit", (event) => {
  event.preventDefault();
  void scan(input.value.trim());
});

loginButton.addEventListener("click", () => {
  void auth0Client?.loginWithRedirect({
    authorizationParams: {
      redirect_uri: window.location.origin + "/",
      audience: authAudience,
    },
  });
});

logoutButton.addEventListener("click", () => {
  void auth0Client?.logout({
    logoutParams: { returnTo: window.location.origin + "/" },
  });
});

void boot();

async function boot() {
  const config = await loadAuthConfig();
  authRequired = Boolean(config.enabled);
  if (!authRequired) {
    return;
  }
  authBar.hidden = false;
  authAudience = config.audience;
  auth0Client = await createAuth0Client({
    domain: config.domain,
    clientId: config.clientId,
    authorizationParams: {
      redirect_uri: window.location.origin + "/",
      audience: authAudience,
    },
    cacheLocation: "localstorage",
  });
  if (
    window.location.search.includes("code=") &&
    window.location.search.includes("state=")
  ) {
    await auth0Client.handleRedirectCallback();
    window.history.replaceState({}, document.title, "/");
  }
  await refreshAuthUi();
}

async function loadAuthConfig() {
  const response = await fetch("/api/auth/config");
  if (!response.ok) {
    return { enabled: false };
  }
  return response.json();
}

async function refreshAuthUi() {
  if (!auth0Client) {
    return;
  }
  const signedIn = await auth0Client.isAuthenticated();
  loginButton.hidden = signedIn;
  logoutButton.hidden = !signedIn;
  if (!signedIn) {
    authUser.textContent = "Sign in with Auth0 to scan.";
    return;
  }
  const user = await auth0Client.getUser();
  authUser.textContent = user?.email || user?.name || user?.sub || "Signed in";
}

async function scan(url) {
  setBusy(true);
  setStatus("Reading the repository.");
  results.replaceChildren();
  try {
    if (authRequired && !(await auth0Client?.isAuthenticated())) {
      setStatus("Log in with Auth0 before scanning.", "error");
      return;
    }
    const headers = { "Content-Type": "application/json" };
    if (authRequired && auth0Client) {
      headers.Authorization = `Bearer ${await auth0Client.getTokenSilently()}`;
    }
    const response = await fetch("/api/scan", {
      method: "POST",
      headers,
      body: JSON.stringify({ url }),
    });
    const body = await response.json();
    if (!response.ok) {
      setStatus(detail(body), "error");
      return;
    }
    render(body);
    setStatus("");
  } catch {
    setStatus("The scan request did not finish.", "error");
  } finally {
    setBusy(false);
  }
}

function render(report) {
  const head = document.createElement("div");
  head.className = "result-head";
  const title = document.createElement("h2");
  title.textContent = `${report.owner}/${report.repo}`;
  const count = document.createElement("p");
  count.textContent = summary(report);
  head.append(title, count);
  results.append(head);
  if (report.skipped_reason) {
    const note = document.createElement("p");
    note.textContent = report.skipped_reason;
    results.append(note);
  }
  for (const finding of report.findings) {
    results.append(findingView(finding));
  }
}

function summary(report) {
  const shown = report.findings.length;
  const total = report.finding_count;
  const files = `${report.files_parsed} files parsed`;
  if (total === shown) {
    return `${files} · ${total} findings`;
  }
  return `${files} · showing ${shown} of ${total} findings`;
}

function findingView(finding) {
  const article = document.createElement("article");
  article.className = "finding";
  const meta = document.createElement("p");
  meta.className = "meta";
  meta.textContent = `${finding.severity} · ${finding.change_type} · ${finding.location}`;
  const detail = document.createElement("p");
  detail.textContent = finding.detail;
  const snippet = document.createElement("p");
  snippet.className = "snippet";
  snippet.textContent = finding.snippet;
  article.append(meta, detail, snippet);
  return article;
}

function detail(body) {
  if (typeof body.detail === "string") {
    return body.detail;
  }
  return "That URL could not be scanned.";
}

function setStatus(message, kind) {
  status.textContent = message;
  status.dataset.kind = kind || "";
}

function setBusy(busy) {
  button.disabled = busy;
  input.disabled = busy;
  loginButton.disabled = busy;
  logoutButton.disabled = busy;
}
