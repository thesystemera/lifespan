# WebSocket + Auth Security / Reliability Audit

This is a request for a security and reliability review of the WebSocket authentication flow in Lifespan.live. Focus on: race conditions, token lifecycle, reconnect storms, and edge cases that could spam the server or leave users in a broken state.

## Context

Lifespan is a personal health data platform (React 18 + FastAPI + PostgreSQL). The app uses two WebSocket connections:

1. **Processing WS** (`/ws/processing`) — real-time job progress (document uploads, insight generation, wearable syncs). Auto-reconnects on disconnect with exponential backoff (max 3 attempts).

2. **Voice WS** (`/ws/voice`) — streaming STT/TTS for a voice chat feature. Connects on demand, no auto-reconnect.

Auth is JWT (HS256 access tokens). The token is stored in `localStorage` and passed as a query parameter to both WebSocket endpoints. An axios interceptor catches 401/403 on REST API calls and redirects to `/login`.

## The Bug That Prompted This Review

A second browser tab with an expired token kept reconnecting to `/ws/processing` in a tight loop, spamming the backend with 403s:

```
backend-1 | INFO: connection rejected (403 Forbidden)
backend-1 | INFO: connection closed
[repeats every few seconds, forever]
```

The root cause was two bugs in `ProcessingContext.jsx`:
1. The reconnect attempts counter was stored on the WebSocket instance itself (`ws.current._attempts`), but `connect()` creates a brand new WebSocket each time — so the counter always reset to 1.
2. `onclose` never inspected the close reason — it treated an auth rejection identically to a network blip.

## Files to Review

| File | Role |
|------|------|
| `frontend/src/context/ProcessingContext.jsx` | Main WebSocket, reconnect logic, token expiry check (`tokenExpired()` helper) |
| `frontend/src/hooks/useVoiceStream.js` | Voice WebSocket, token expiry check on close |
| `frontend/src/services/api.js` | Axios interceptor — clears session + redirects on 401/403 |
| `frontend/src/context/AuthContext.jsx` | Auth state: login, logout, token/user in `localStorage` |
| `backend/routers/ws.py` | Processing WS endpoint — JWT decode, close code 4001 |
| `backend/routers/voice.py` | Voice WS endpoint — accepts first, then sends error + closes on bad token |
| `backend/core/security.py` | `decode_token()` — shared JWT helper |

## Specific Questions

1. **Close code 4001** — the processing WS sends `close(code=4001)` on auth failure. The frontend `onclose` never inspects `event.code`. Should it? Under what circumstances does the browser surface this code vs. masking it as 1006?

2. **Voice WS auth pattern** — the voice endpoint `accept()`s the WebSocket FIRST, then sends `{"type": "error", "message": "Invalid token"}` and closes. This means `onopen` fires, the client briefly thinks it's connected, then gets kicked. Compare to the processing WS which rejects before accept. Is one pattern strictly better, or are there tradeoffs?

3. **Token in query string** — both WebSockets pass the JWT as a URL query parameter. This means the token appears in server logs, proxy logs, and browser history. Is there a practical alternative (e.g., cookie-based auth for the WS upgrade, or a ticket/exchange pattern)?

4. **localStorage token manipulation** — the axios interceptor directly calls `localStorage.removeItem('token')` instead of calling `AuthContext.logout()`. This means `AuthContext`'s `token` state variable stays truthy, and any component reading `useAuth().token` won't see the logout. The ProcessingContext's `connect` function ALSO reads from `localStorage` directly. Is this split-brain a real problem, or is the `window.location.href = '/login'` redirect fast enough to paper over it?

5. **Race: WS reconnect vs. API 401** — imagine this sequence:
   - Token expires
   - WebSocket `onclose` fires, schedules reconnect in 2s
   - User triggers an API call, gets 401
   - Axios interceptor clears localStorage, sets `window.location.href = '/login'`
   - Before the navigation completes, the scheduled `setTimeout` fires and calls `connect()`
   - `connect()` reads token from localStorage — **it's already been cleared by the interceptor**
   - `connect()` bails out (no token), no harm done
   
   Is this reasoning correct? Are there edge cases where the interceptor's `window.location.href` assignment doesn't prevent the scheduled reconnect from firing?

6. **tokenExpired() JWT decode** — the frontend decodes the JWT payload (base64, no verification) to check `exp`. This is safe since it's only used to decide "should I bother connecting?" The actual auth decision is made by the server. But are there edge cases where this client-side expiry check could be wrong (clock skew, malformed token), causing unnecessary redirects or failing to redirect when it should?

7. **Stale tabs after server restart** — if the backend restarts and tokens remain valid (JWT is stateless), everything should work. But if tokens are invalidated server-side (e.g., secret rotation, user password change), the client has no way to know until a connection fails. Is the current behavior (reconnect → fail → detect expiry → redirect) reasonable, or should there be a proactive token validation?

8. **Voice WS: no reconnect but silent failure** — the voice WS `onclose` checks token expiry and redirects to login if expired. But if the token is valid and the connection just dropped (network), it sets `voiceReady=false` and leaves the user on the page. The user has to manually toggle voice off/on. Is this acceptable UX or should there be a prompt?

## Desired Outcome

This isn't a penetration test — it's a reliability review. The primary goal is: **no reconnect storm under any auth failure scenario**. Secondary goals: token hygiene, edge case coverage, race condition analysis.

Please report:
- Any remaining paths that could cause a reconnect loop or server spam
- Security concerns with the current token-handling patterns
- Recommendations ranked by risk (high/medium/low)
