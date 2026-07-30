/**
 * Client-side session handling.
 *
 * One module owns the token: where it is stored, how it gets onto a request,
 * and what happens when the server stops accepting it. Nothing else in the page
 * reads storage or sets an Authorization header — callers use `authFetch` and
 * treat it as ordinary `fetch`.
 *
 * Storage is `localStorage`, which is the right fit for a bearer-token API and
 * the honest trade-off to state plainly: a successful XSS on this page can read
 * the token, which an httpOnly cookie would prevent. Cookies in turn need CSRF
 * defences and do not suit the `Authorization: Bearer` scheme the API speaks.
 * The mitigations that matter here are the short token lifetime, the
 * server-side revocation on logout, and never rendering untrusted text as HTML.
 */

const TOKEN_KEY = "personaChat.accessToken";
const USER_KEY = "personaChat.user";

/** Callbacks to run when the server rejects our token. */
const unauthorizedHandlers = new Set();

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    // Private-browsing modes can throw on access. Treat it as "no session"
    // rather than breaking the page; the user can still log in per-tab.
    return null;
  }
}

export function getUser() {
  try {
    const raw = localStorage.getItem(USER_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function saveSession(token, user) {
  try {
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(user));
  } catch {
    /* Storage unavailable — the in-memory session still works for this page. */
  }
}

/**
 * Forget the local session. This is the part of logout that actually ends the
 * session in this browser; `POST /auth/logout` is what stops a copy of the
 * token being used elsewhere.
 */
export function clearSession() {
  try {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
  } catch {
    /* nothing to clear */
  }
}

/** Register a callback for "the server says we are not logged in". */
export function onUnauthorized(handler) {
  unauthorizedHandlers.add(handler);
  return () => unauthorizedHandlers.delete(handler);
}

function handleUnauthorized(detail) {
  clearSession();
  for (const handler of unauthorizedHandlers) {
    try {
      handler(detail);
    } catch (err) {
      console.error("[auth] unauthorized handler failed", err);
    }
  }
}

/**
 * `fetch` with the access token attached.
 *
 * A 401 means the token is gone, expired or revoked, so the session is dropped
 * and the login screen comes back — every caller gets that for free instead of
 * checking for 401 itself. The response is still returned, so a caller that
 * cares can inspect it.
 *
 * @param {string} url
 * @param {RequestInit} [options]
 * @returns {Promise<Response>}
 */
export async function authFetch(url, options = {}) {
  const token = getToken();
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);

  const res = await fetch(url, { ...options, headers });
  if (res.status === 401) {
    // Read the reason without consuming the body the caller may want: clone
    // first, and tolerate a non-JSON body.
    let detail = "Your session has expired — please log in again.";
    try {
      const body = await res.clone().json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      /* keep the default message */
    }
    handleUnauthorized(detail);
  }
  return res;
}

/** Turn a FastAPI error body into one line a human can act on. */
async function errorMessage(res, fallback) {
  let body;
  try {
    body = await res.json();
  } catch {
    return `${fallback} (HTTP ${res.status})`;
  }
  const { detail } = body;
  if (typeof detail === "string") return detail;
  // 422 from Pydantic: a list of {loc, msg}. Show the first real problem,
  // named by field, since that is the one the user has to fix.
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0];
    const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : null;
    const message = (first.msg || "").replace(/^Value error,\s*/, "");
    return field ? `${field}: ${message}` : message || fallback;
  }
  return fallback;
}

/**
 * Create an account. Does not log in — the caller follows up with `login`, so
 * there is one path that produces a session.
 * @throws {Error} with a message suitable for display.
 */
export async function register({ email, username, password }) {
  const res = await fetch("/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, username, password }),
  });
  if (!res.ok) throw new Error(await errorMessage(res, "Could not create the account."));
  return res.json();
}

/**
 * Exchange credentials for a token and remember it.
 * @throws {Error} with a message suitable for display.
 */
export async function login({ identifier, password }) {
  const res = await fetch("/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ identifier, password }),
  });
  if (!res.ok) throw new Error(await errorMessage(res, "Could not log in."));
  const data = await res.json();
  saveSession(data.access_token, data.user);
  return data.user;
}

/**
 * End the session: revoke the token server-side, then drop it locally.
 *
 * The local clear happens whatever the request does. A network failure must not
 * leave someone logged in on a shared machine because the server could not be
 * reached, and the token expires on its own regardless.
 */
export async function logout() {
  try {
    await authFetch("/auth/logout", { method: "POST" });
  } catch (err) {
    console.warn("[auth] logout request failed; clearing locally anyway", err);
  } finally {
    clearSession();
  }
}

/**
 * Confirm a stored token is still accepted, returning the fresh user or null.
 *
 * Called on page load: a token can be expired, revoked, or signed with a key
 * the server has since rotated, and only the server can say. Also picks up
 * changes to the account made elsewhere.
 */
export async function loadCurrentUser() {
  if (!getToken()) return null;
  let res;
  try {
    res = await authFetch("/auth/me");
  } catch {
    // Offline. Keep the stored token — it may still be valid — and let the
    // cached user render the shell.
    return getUser();
  }
  if (!res.ok) return null;
  const user = await res.json();
  saveSession(getToken(), user);
  return user;
}
