# Security policy

## Reporting a vulnerability

Use GitHub's private **Report a vulnerability** form on the repository's **Security** tab. Do not
open a public issue for anything that lets someone read or change data they should not.

## Supported versions

Only the newest release gets fixes.

## What HMedia protects

HMedia holds a household's private pictures, videos and the words read from them.

- Every route checks HMC's sign-in token inside the app. A path that bypasses the reverse proxy
  gets no free pass.
- The token is verified locally against HMC's keys. The app refuses to start without them.
- Only HMC's own token reaches the menu, events, classify and admin routes. The `X-HM-Actor`
  header is written to the log and is never treated as authority.
- Secrets set in the app (the Telegram token, the Imgflip login) are stored sealed with a key
  HMC generates.
- `/api/metrics` answers private callers only, or a caller with `METRICS_TOKEN`.
- `/api/v1` is read-only: a bearer token and signed image URLs.

## Accepted

- Anyone the household lets in can read and correct every item. There is no per-picture permission.
- An administrator sees everything the app holds.
- Copies do not un-copy: a deleted picture cannot be recalled from a device that already has it.
- Outside AI is used only when the household turns it on in HMC. Then what is sent leaves the server.
