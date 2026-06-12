# Integrations Landscape

Status: all in Google OAuth testing mode (100-user cap, whitelisted users only). Production reviews deferred until real user onboarding.

## Currently implemented

| Integration | Auth | Data pulled | Lookback | Status |
|---|---|---|---|---|
| **Gmail** | Google OAuth2 | Health emails → AI extraction (labs, meds, diagnoses, appointments) from body + attachments | 5yr default | Testing mode |
| **Google Drive** | Google OAuth2 | Health files → AI extraction pipeline | Latest 20 files | Testing mode |
| **Fitbit** | PKCE OAuth2 (native) | Steps, distance, calories, sleep stages, resting HR, weight, SpO2, HRV | 30 days | Code ready, no credentials yet |
| **Oura** | PKCE OAuth2 (native) | Sleep, activity, readiness, workouts | Per-request range | Code ready, no credentials yet |
| **Withings** | PKCE OAuth2 (native) | Weight, body comp, BP, sleep, activity | Incremental | Code ready, no credentials yet |

All five use refresh tokens — server-side cron can sync daily without user interaction. No companion app needed for any of them.

## Provider review difficulty (platform/multi-user)

| # | Provider | Sandbox | Production | Notes |
|---|---|---|---|---|
| 1 | **Withings** | Instant | ~1-2 weeks | Standard review, most platform-friendly |
| 2 | **Fitbit** | Instant | ~1-3 weeks | Server app type, privacy policy + ToS required, 8hr token expiry |
| 3 | **Google** | Instant (testing) | ~4-6 weeks | Demo video, verified privacy policy, detailed review |
| 4 | **Oura** | Instant | Unknown | Partner program, selective — pitch required |

All four give sandbox/test credentials instantly. Production reviews don't block development.

## Fitbit specifics

- Register at dev.fitbit.com
- App type: "Server" (web backend syncing on behalf of users)
- Needs: privacy policy URL, ToS URL, app description, scope list
- Rate limited even at production tier
- 8-hour access tokens — refresh logic must be solid (already handled in code)

## Oura specifics

- Register at cloud.ouraring.com/developer
- Sandbox works instantly for development
- Production access requires business inquiry form (ouraring.com/business)
- Selective — wants to see real product and user base before granting production

## Withings specifics

- Register at developer.withings.com
- Standard developer portal
- Non-standard API (action-based POST rather than RESTful) — client already built for this
- Most straightforward platform approval process

## Google specifics

- OAuth consent screen with sensitive scopes (gmail.readonly, drive.readonly)
- Production verification requires: verified privacy policy, ToS, demo video showing data usage
- 4-6 week review timeline typical

## What needs companion app

- **Apple Health (HealthKit)** — no web API, on-device only. Requires iOS app reading HealthKit → pushing to backend
- **Android Health Connect** — limited cloud API, most data routes through on-device. Requires APK
- Mobile app is the last mile for the two platform health stores, not the foundation

## Web-only integrations that could be added later

Garmin, Whoop, Strava, Dexcom/Freestyle Libre (CGM), Cronometer, Omron/Qardio (BP), Polar — all have web APIs with OAuth2 and refresh tokens.

## Env vars needed

```
# Fitbit
FITBIT_CLIENT_ID=
FITBIT_CLIENT_SECRET=
FITBIT_REDIRECT_URI=http://localhost:8000/integrations/fitbit/callback

# Oura
OURA_CLIENT_ID=
OURA_CLIENT_SECRET=
OURA_REDIRECT_URI=http://localhost:8000/integrations/oura/callback

# Withings
WITHINGS_CLIENT_ID=
WITHINGS_CLIENT_SECRET=
WITHINGS_REDIRECT_URI=http://localhost:8000/integrations/withings/callback
```

All already defined in `core/config.py` — just need values populated.

## Key files

- OAuth flows: `backend/services/wearable/oauth.py`
- API clients: `backend/services/wearable/clients.py`
- Sync logic: `backend/services/wearable/sync_fitbit.py`, `sync_oura.py`, `sync_withings.py`
- Router: `backend/routers/integrations.py`
- Config: `backend/core/config.py`
- Gmail sync: `backend/services/gmail/sync_gmail.py`
- Drive sync: `backend/services/drive/sync_drive.py`
