# Hydrova Pro 3.5.3

**Every drop. Under control.**  
Setup, hosting and user guide — logo edition with persistent login and notifications.

Hydrova is a Python/FastAPI and SQLite residential water management prototype for apartments, rental buildings and PGs. The dashboard uses simulated water movement. ESP32 telemetry is supported separately; no real pump commands are issued.

This edition includes the 3.5.3 logo, persistent sign-in and notification restoration, the earlier notification diagnostics and mobile installation behavior. It does **not** include the later dark mode, Android installation diagnostic or APK build-kit changes.

## 1. Who needs to do what?

| Person | Required actions |
| --- | --- |
| Host / project administrator | Install Python, configure Hydrova, optionally configure Google sign-in, set one push contact email, run the server and HTTPS tunnel. |
| Building owner | Create an account and building, invite residents, optionally install the mobile web app, allow notifications once. |
| Resident | Obtain an invitation code from the owner, create an account, optionally install the mobile web app, allow notifications once. |

Owners and residents using an already hosted website do **not** need Python, VS Code, ngrok, Google Cloud credentials or their own notification service. They only need the public HTTPS link.

## 2. Choose the correct installation method

### A. Updating an existing Hydrova installation

1. Stop Uvicorn (Ctrl+C). Stop ngrok if the site is being shared while you update.
2. Back up the entire existing application folder, including `.env`, `hydrova.db`, `hydrova-buildings/` and any custom files. If you use `HYDROVA_DB`, back up that database and its sibling `<database-stem>-buildings/` folder instead. Do this while the server is stopped.
3. Extract the persistence **update** ZIP. Copy `main.py`, `push_support.py` and the contents of `static/` into the existing folder containing `main.py`, replacing matching files. Keep the existing `.env`, databases, Python environment and `requirements.txt`.
4. Check dependencies using the commands in section 4. Keep your current Google client ID and public hostname.
5. Restart Uvicorn and ngrok. Refresh the site (Ctrl+F5 on desktop), sign in again if needed, and enable notifications once if needed.

Do not run this patch by itself as a fresh project: it does not contain the original dependency file or environment template. Use the complete 3.5.3 package for a new installation, or apply this patch to the full 3.5 release. Copying only these selected release files will not undo unrelated files or modifications from later versions; use a clean 3.5.3 source folder if you need an exact baseline.

### B. First-time installation (complete package)

Requirements: Python 3.11 or newer, internet access for dependency installation, a modern browser, and Windows PowerShell (commands below). VS Code is optional. Google Cloud and ngrok accounts are only required if using those services.

Extract the **complete** ZIP to a convenient folder, for example `D:\Hydrova_Pro_3_5_3`. Open the actual folder containing `main.py` and `requirements.txt`. Windows ZIP extraction can create a nested directory.

```powershell
cd D:\Hydrova_Pro_3_5_3
Get-ChildItem -Force
```

If `main.py` or `requirements.txt` is missing, locate the actual app directory:

```powershell
Get-ChildItem -Recurse -Filter requirements.txt
```

Navigate to the directory shown before running the following commands. Replace the example path with your actual path.

## 3. Configure the environment (.env)

For a fresh install, copy the supplied template (only if `.env` does not exist):

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

If you already have a working `.env`, edit it instead of replacing it. If the template is missing, create `.env` in the same directory as `main.py` and use the example below. Save it as `.env`, not `.env.txt`.

```dotenv
# Use 1 only for private local demo testing; use 0 before sharing online.
HYDROVA_DEMO=0
# Optional: Google sign-in (leave blank for email/password only).
GOOGLE_CLIENT_ID=
# Leave empty for self-service registration of separate buildings.
HYDROVA_GOOGLE_OWNER_EMAILS=
HYDROVA_GOOGLE_RESIDENT_EMAILS=
# Optional legacy workspace device key. New owners generate theirs in Settings.
HYDROVA_DEVICE_KEY=
# REQUIRED for push: replace with the host's real contact email.
HYDROVA_PUSH_EMAIL=your-email@example.com
```

| Setting | What it does |
| --- | --- |
| `HYDROVA_DEMO` | Enables public demo credentials when `1`. Use `0` for shared demonstrations; existing demo logins are rejected. Simulation for registered buildings is still available. |
| `GOOGLE_CLIENT_ID` | OAuth web client ID, ending in `.apps.googleusercontent.com`. Optional for normal email registration. |
| `HYDROVA_GOOGLE_OWNER_EMAILS`, `HYDROVA_GOOGLE_RESIDENT_EMAILS` | Optional legacy shared-workspace allowlists. Leave blank for new registrations; preserve only intentionally configured legacy accounts. Never overlap the two lists. |
| `HYDROVA_PUSH_EMAIL` | Administrator contact for Web Push authentication, entered once. It is not a recipient list. New users do not need to be added here. |
| `HYDROVA_DEVICE_KEY` | Optional secret for legacy telemetry. Registered owners can generate their own building keys. |
| `HYDROVA_DB` | Optional database file path. By default the app uses `hydrova.db` beside `main.py`. |

No Firebase or paid notification API is needed. Do not share `.env`, device keys, session tokens, ngrok tokens, or database backups. Use the actual administrator email for push; the example is a placeholder.

## 4. Install dependencies and start the Python backend

For a fresh installation, create a virtual environment once:

```powershell
python --version
python -m venv .venv
```

Use the same interpreter for installing packages and launching the app. There is no need to activate the virtual environment in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -c "import fastapi, uvicorn, google.auth, pywebpush, cryptography; print('Dependencies ready')"
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

For an existing project with a virtual environment in a different folder, use the same working interpreter path instead. Use **one Uvicorn worker**, since the simulation and push dispatch run in the server process.

Open these local addresses:

- Website: http://localhost:8000
- API documentation: http://localhost:8000/docs
- Backend health: http://localhost:8000/api/health (expect status `ok` and version `3.5.3`).

The database and necessary tables are created automatically. For a private local demo only, set `HYDROVA_DEMO=1` and restart; the demo credentials are `owner@hydrova.demo` / `HydrovaOwner123` and `resident@hydrova.demo` / `HydrovaResident123`. These are publicly known credentials and share a legacy workspace. Disable them before creating a public tunnel.

For macOS/Linux, use `python3 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt` and `.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000`.

## 5. Optional: Google sign-in

Only the host configures this once for the website. Users can then register themselves. No Google account is required for email/password registration.

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or select a project.
2. Open [Google Auth Platform – Branding](https://console.cloud.google.com/auth/branding). Enter the app name Hydrova, support email and developer contact details. Supply real homepage and privacy-policy URLs if required for publishing; this edition does not ship a privacy-policy page.
3. Open [Audience](https://console.cloud.google.com/auth/audience). Select External for users outside your organization. Follow Google's current testing and publishing requirements. If your configuration restricts access, add your test accounts or complete the required production setup. Basic sign-in may be exempt from test-user limits; additional scopes or organization policies can change access.
4. Open [Clients](https://console.cloud.google.com/auth/clients), create an OAuth client of type **Web application** and add these Authorized JavaScript origins:

   ```text
   http://localhost
   http://localhost:8000
   https://YOUR-PUBLIC-HOSTNAME
   ```

   Use the actual HTTPS origin from section 6 (no path, trailing slash, hash or `/docs`). You can add `http://127.0.0.1:8000` if you also use that exact local origin. Hydrova uses the Google Identity Services JavaScript credential callback, so no redirect URI is needed for this flow.
5. Copy the client ID to `GOOGLE_CLIENT_ID` in `.env`. Do not put a client secret in the frontend. Keep the legacy email lists blank for self-service registration.
6. Restart Uvicorn. Open Hydrova and test Continue with Google. A new verified Gmail or Google Workspace user completes the account and building setup. An existing Google-linked user signs in directly. An existing password-only account must continue to use its password; automatic Google account linking is not implemented.

If `origin_mismatch` occurs, check the exact origin and ensure you edited the OAuth client whose ID is in `.env`. Google may require time to propagate changes or additional branding/domain verification. Do not invent policy URLs or request unrelated Google scopes.

## 6. Temporary public hosting with ngrok

1. Disable demo access (`HYDROVA_DEMO=0`) and restart the Python server. Use an isolated demonstration database with dummy data and share only with trusted testers. This app has not undergone a production security audit.
2. Create an account at [ngrok](https://ngrok.com/) and install the [Windows agent](https://ngrok.com/download/windows). Open a new PowerShell window and run:

   ```powershell
   ngrok version
   ```

   If not recognized, reopen PowerShell after installation or run the extracted executable directly (example `& 'C:\ngrok\ngrok.exe' version`).
3. Copy your private token from [the ngrok dashboard](https://dashboard.ngrok.com/get-started/your-authtoken) and configure it once:

   ```powershell
   ngrok config add-authtoken 'YOUR_ACTUAL_AUTHTOKEN'
   ngrok config check
   ```

   Replace the placeholder, do not add a `$` prefix, and never post the token in a screenshot. Revoke and replace a token if exposed.
4. While Uvicorn runs on port 8000, open a second terminal and run:

   ```powershell
   ngrok http 8000
   ```

5. Copy the HTTPS URL shown next to **Forwarding**. That is the public website link. `localhost:8000` works only on the host computer, and `127.0.0.1:4040` is the local tunnel inspector, not the public website.
6. Add the public origin in Google Cloud if using Google sign-in. Open the public URL in a normal browser and complete any ngrok browser warning. Test on a phone with mobile data before sharing.

Both terminals and the host computer's internet connection must remain active. Prevent the host from sleeping during a demo. Press Ctrl+C in the ngrok terminal to take the site offline. A changed hostname means a new browser origin: Google origins, app installation, saved logins and notification subscriptions may need to be configured again. Use the same hostname whenever possible.

## 7. Owner and resident onboarding

### Building owner

1. Open the public Hydrova link (or local URL when testing on the host). Select Get started / Create your account.
2. Use email and a password of at least 12 characters, or Continue with Google if enabled.
3. Select Owner, enter your name and building name, and finish registration.
4. Save the initial invitation code when shown. To rotate it, open Settings and select Generate resident invitation. The old code becomes invalid for future signups; existing residents remain members.
5. Share the invitation code privately with your residents. Use My residents to see who has joined.
6. Enable phone notifications as described below. No administrator email entry is required for each owner.

### Resident

1. Ask your owner for the current invitation code and website link.
2. Register using email/password or Google. Select Resident, enter the invitation code and complete signup.
3. Use My owner to find the owner's details, Report an issue to send a private water complaint, and Notice board to see building announcements.
4. Enable notifications once on each device where you want alerts.

Each newly registered account belongs to one building. Residents cannot access device status, motor controls, pump schedules or other owner-only settings. Legacy demo/configured accounts do not have normal isolated building memberships. Email verification, password reset and account deletion are not implemented in this edition; do not use production customer data.

## 8. Install Hydrova on a phone (PWA)

Hydrova is a Progressive Web App, not an Android APK. Installation is controlled by the browser. Use the public HTTPS URL rather than the host's local address.

**Android:** Open the link in Chrome (normal mode). Tap Install app when available, or Chrome menu → Add to Home screen / Install app. Confirm the installation. If the browser only offers a shortcut, it has not approved standalone installation; a shortcut can still open the website. This edition hides the website's Android install button when Chrome has not supplied its native prompt. Do not expect an APK download.

**iPhone/iPad:** Open the link in Safari, tap Share → Add to Home Screen, and confirm. Launch Hydrova from the new icon. Web Push on iOS/iPadOS requires version 16.4 or later and a Home Screen web app. Apple does not let the website open the system installation dialog programmatically.

Desktop users can use the website normally. The install option is hidden on desktop and in the standalone app in this edition. The installed app and browser may have separate storage, especially on iOS, so the first sign-in inside the app can be required.

## 9. Notifications — one-time setup and testing

### Host

- Install `pywebpush` and `cryptography` through `requirements.txt`.
- Set `HYDROVA_PUSH_EMAIL` once in `.env` to your real administrator contact email and restart. No separate email list, Firebase setup, or per-owner credentials are needed.
- The server automatically creates VAPID Web Push keys in its main database. Preserve that database and keep the private keys confidential.
- Keep the Python backend, HTTPS tunnel and internet connection running. Notifications are sent to authenticated device subscriptions, scoped to each user's building and role.

### Every owner and resident

1. Open the installed Hydrova app (or a supported browser), sign in, and open Notifications.
2. Tap **Enable notifications** and allow the browser/OS permission. This is required once per device/browser origin; websites cannot grant the permission silently.
3. Tap **Test phone display** and check the notification tray. This tests local display only.
4. Tap **Send test notification** and check the notification tray. If the push service accepts the request but no notification appears, check the device settings; acceptance does not guarantee delivery.
5. Close and reopen Hydrova without signing out. Check that your account is restored and notifications remain enabled. Test a real application event (e.g. the owner publishes a notice or a resident sends a report) using two accounts in the same building.

| Alert | Recipient |
| --- | --- |
| Low overhead water (simulation) | Owner and resident |
| Sump reserve/recovery, overhead fill limit, emergency stop (simulation) | Owner |
| Device low-water telemetry | Owner |
| New resident issue | Owner |
| Owner reply/status update on a report | Reporting resident |
| New building notice | Residents in that building |

Notifications are best-effort. The server discards stale queued events, and repeated threshold warnings are throttled. No SMS, WhatsApp or email alerts are sent by this edition. Do not depend on push delivery for critical safety events.

## 10. Persistent login and notification behavior

- Closing the app, refreshing, or restarting the server should not sign you out if the same origin, browser storage, and database are preserved and the session remains valid.
- The last account is stored locally on the device using a bearer token. On successful restoration, the session is renewed for 30 days. An expired or revoked session requires a fresh sign-in. Notification dispatch also requires a valid session, so delivery can cease if the user stays signed out or inactive past expiry.
- Explicit notification consent is remembered per account/device. On reopening, the app attempts to restore an existing subscription or subscribe again without another permission dialog if the OS already granted permission.
- Deliberately signing out clears the local session and disables that device's notifications for the account. After signing in again, enable notifications if needed. A deliberate Disable notifications action also clears the saved consent.
- Clearing site data, reinstalling the browser/app, changing the hostname, revoking OS permission, or replacing the database may require signing in and enabling notifications again. Use persistent sign-in only on trusted devices; tokens are readable by scripts on this origin.

## 11. Using Hydrova's features

| Area | What to do |
| --- | --- |
| Overview | View both simulated tank levels, water reserve and recent changes. Owners can pause/resume simulation. |
| Motor control | Select Automatic, Manual or Scheduled. Default overhead start/stop are 30%/95%; sump reserve is 10%. |
| Automatic sump recovery | When low-water protection stops the pump, simulated refill raises the sump to reserve + 20 percentage points (30% by default, capped at 100%). Automatic restart occurs only if safe and permitted by the mode; manual mode does not restart itself. |
| Pump schedule | Owner configures a daily start and stop time in IST; overnight schedules are supported. Safety limits override schedules. |
| Emergency stop | Owner presses Emergency stop motor. It locks all modes and persists across restarts. Reset leaves the simulated motor OFF in manual mode. |
| Notice board | Owner publishes or withdraws notices; optional start/end dates and times are in IST. Residents read current notices. |
| Resident messages | Resident submits an issue; owner replies or updates its status. |
| My residents / My owner | View contact details for the current building only. |
| Tanker plans | Owner records local tanker plans; this is not a supplier booking integration. |
| Water history | Review historical simulated readings and export data. |
| Device status | Owner sees separately received sensor telemetry; not the simulation dashboard. |

## 12. Optional ESP32 API integration

A registered owner can generate a building-specific device key in Settings. Keep the key private. For a legacy workspace, `HYDROVA_DEVICE_KEY` must be configured by the host with a securely generated secret; use a separate key for each actual installation where supported.

Send JSON to `POST /api/device/telemetry` on the HTTPS host, with the header `X-Device-Key` and `Content-Type: application/json`:

```json
{
  "overhead_percent": 75,
  "underground_percent": 60,
  "pump_running": false,
  "incoming_supply": true
}
```

For a software-only test, open `/docs`, click Authorize, enter the building device key under APIKeyHeader (not HTTPBearer), expand the telemetry endpoint, select Try it out, enter JSON and Execute. Check Device status as the owner. Readings become stale after 120 seconds without new telemetry. Other user APIs use a separate Hydrova bearer session token. API schemas are available at `/docs` and `/openapi.json`.

No ESP32 firmware or physical motor commands are included in this package. Do not connect a real mains-powered motor to this prototype without independently validated local safety interlocks and qualified electrical installation.

## 13. Troubleshooting

| Problem | Check / fix |
| --- | --- |
| `requirements.txt` or `.env.example` not found | Locate the folder containing `main.py`; use the complete package for a fresh setup. |
| `No module named uvicorn` | Install requirements using the exact Python executable used to launch the server. |
| Port 8000 already in use | Stop the previous server or choose a different port and update the tunnel and OAuth origin accordingly. |
| `ngrok` not recognized | Install the Windows agent, reopen PowerShell, or use the full executable path. |
| ngrok says it received zero arguments | Put the actual token in single quotes, without an extra `$` prefix. |
| Public link fails | Check local website and backend health, ngrok terminal, internet connectivity and forwarding port. |
| Google login absent | Check `GOOGLE_CLIENT_ID`, dependencies and backend restart. |
| Google `origin_mismatch` | Add the exact public HTTPS origin to the correct OAuth web client. |
| Google user denied | Check OAuth audience, test-user restrictions, account type and Google policy messages. |
| Android install unavailable | Chrome controls installability. Try the browser menu in normal mode; use the browser website if standalone installation is unavailable. |
| Server notifications disabled | Check `HYDROVA_PUSH_EMAIL`, `pywebpush`, `cryptography` in the working environment and restart. |
| Local display test fails | Allow notifications in browser and phone settings; on iOS open the Home Screen app. |
| Push 401/403 | Check server contact email and authentication keys; disable and re-enable subscriptions if needed. |
| Push 404/410 | Subscription expired; disable then enable notifications. |
| Test accepted but not displayed | Check phone notification settings, Do Not Disturb, browser restrictions and connectivity. |
| Notification status resets | Use same origin and account; check consent, session expiry, site data and preserved database. |
| Logged out after closing | Check site storage restrictions, hostname, session expiry and whether the updated `app.js` and backend are running. |
| Telemetry 422 | Inspect Swagger's response body for the exact validation issue; use the documented JSON field names/types. |
| Old UI after update | Refresh with Ctrl+F5, close and reopen the app. Clearing site data is a last resort because it removes saved login/consent. |

For debugging, collect the exact error message, relevant server log and browser/device type. Redact tokens, invitation codes, emails, and other private information before sharing screenshots.

## 14. Before sharing and ongoing maintenance

- Keep the server on one worker, preserve the HTTPS hostname, and back up the main database and building database directory together while stopped. They contain account data, settings, messages, notices, sessions and push keys.
- Use `HYDROVA_DEMO=0`, dummy data and trusted testers; do not deploy as a public production service yet. The prototype needs stronger session security, rate limiting, email verification, recovery/deletion workflows, privacy policy, secure hosting, monitoring and independent security review.
- Restart Uvicorn after changing `.env` or backend code. No separate frontend server is required.
- A successful test does not establish physical safety or reliable mobile delivery. Real water supply, physical motor control and independent hardware protection need separate engineering and testing.

## 15. Release verification and reference links

The original 3.5.3 persistence update reports 15 passing backend tests with mocked push delivery and browser storage/subscription checks. Real phone installation, live Google authentication in standalone mode and live push delivery were not verified in that release. This README repackaging does not change the application code or rerun its original test suite.

Official setup references (for external services):

- [Google Identity Services setup](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid)
- [Google ID token verification](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token)
- [ngrok getting started](https://ngrok.com/docs/start) and [Windows installation](https://ngrok.com/download/windows)
- [Apple Web Push documentation](https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers)

