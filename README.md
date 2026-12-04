# J.A.R.V.I.S. — your personal AI assistant (Gemini-powered)

A refined British assistant that runs on **your computer** and connects to **your Android phone**.
He reads and edits your Google Calendar, reads, summarises and answers your Gmail, keeps track of your
projects and to-do list, and helps you plan your day. You can talk to him or type.

```
 ┌──────────── your computer ────────────┐          ┌──── Android phone ────┐
 │  JARVIS server (Python)               │  Wi-Fi / │  Installed web app     │
 │   ├─ Gemini brain + tool calling      │◄────────►│  (same dashboard,      │
 │   ├─ Google Calendar + Gmail (OAuth)  │ Tailscale│   voice + text)        │
 │   ├─ Projects / tasks / memory (SQLite)│          └────────────────────────┘
 │   └─ Dashboard (desktop app window)   │
 └───────────────────────────────────────┘
```

## What he can do

| Area | Examples |
|---|---|
| **Calendar** | Works across personal + work accounts. “What's on tomorrow?” · “Book a meeting with sam@acme.com Thursday afternoon with a Meet link” · “Move my 3pm to 5” · “Cancel the dentist” · “When am I free on Friday?” |
| **Email** | “Summarise my unread emails” · “Anything urgent from Sarah?” · “Reply to the invoice email saying we'll pay Friday” · “Draft a follow-up to the investors” · “Archive the newsletters” |
| **Projects** | “New project: website relaunch, due 1 December, high priority” · “Add a task to write the homepage copy, 2 hours” · “I finished the wireframes” · “How are my projects going?” |
| **Planning** | “Plan my day” — he combines free calendar slots, deadlines, priorities and estimates, proposes a timed plan and puts focus blocks in your calendar once you agree. |
| **PC control** | “Open Spotify”, “open my invoices folder”, “pause the music”, “volume to 30%”. |
| **Web & wake word** | “Hey JARVIS” opens a call · “What's the latest on…?”, “weather tomorrow?” (Google Search, with sources). |
| **Claude agents** | “Get the agents to add a contact form to my website and test it” · “How are the agents doing?” · “Allow it” · “Create a specialist for SEO” — JARVIS supervises a team of Claude coding agents on your PC or in the cloud, using **your Claude subscription**. See [Claude agents](#claude-agents-supervised-coding-team). |
| **Memory** | “Remember that I prefer meetings after 10am” · “Remember Pepper is my business partner” — remembered in every conversation. |
| **Proactive** | Spoken reminder 10 minutes before each meeting, overdue-task awareness, morning briefing button. |

**Safety:** anything outward-facing — sending/replying to email, inviting people, cancelling events — is
**prepared but held for your approval**. JARVIS reads it back and asks “Shall I send it?”; you say yes or tap
**Approve** on the dashboard. (Toggle in Settings.)

---

## 1. Get a Gemini API key (5 min)

1. Go to **https://aistudio.google.com/apikey** and sign in with your Google account.
2. Click **Create API key** and copy it.

> **About your “Gemini subscription”:** the Gemini app subscription (Google AI Pro/Ultra) and the
> **Gemini API** are billed separately — the app subscription does **not** include API usage. JARVIS uses
> the API key. The API has a **free tier** that comfortably covers personal use; if you hit limits, enable
> billing on the key in AI Studio (pay-as-you-go, typically a few dollars a month for one person on Flash).

## 2. Install (Windows)

1. Install **Python 3.10+** from https://www.python.org/downloads/ (tick **“Add python.exe to PATH”**).
2. Download this repository (green **Code** button → *Download ZIP*) and unzip it, e.g. to `Documents\JARVIS`.
3. Double-click **`install.bat`**. It installs everything, creates a **JARVIS icon on your desktop**, and opens
   `.env` in Notepad. Fill in:
   ```ini
   GEMINI_API_KEY=paste-your-key-here
   JARVIS_ACCESS_CODE=a-long-passcode-you-will-type-once-per-device
   TIMEZONE=Europe/London        # your zone, e.g. Asia/Jerusalem, America/New_York
   ```

**macOS / Linux:** run `./install.sh`, edit `.env`, start with `./jarvis.sh`.

## 3. Connect Google Calendar & Gmail (10 min, once)

JARVIS talks to Google with **your own** private Google key, so your data never goes through anyone else's server.
Google requires you to create that key yourself — JARVIS walks you through it:

1. Start JARVIS and open **Settings (⚙) → Google account**. You'll see a 6-step guide with direct links
   (on the desktop they open in your normal browser, where you're signed in to Google).
2. Follow the steps: create a project → enable the Calendar and Gmail APIs → set up the consent screen →
   **add your own Gmail as a test user** → create an OAuth client of type **Desktop app** → **Download JSON**.
3. Press **Upload credentials file** and pick the JSON you downloaded.
4. Press **Sign in with Google**. A Google page opens in your browser. You'll see *“Google hasn't verified this
   app”* — expected for your private app: click **Continue**, tick all permissions, allow. The dashboard turns
   green within a few seconds.

> While the app is in “Testing” mode Google expires the sign-in after 7 days. To avoid re-connecting weekly,
> go to the OAuth consent screen / Audience page and click **Publish app** (no review is needed for personal use
> with your own account; you'll just keep seeing the “unverified” notice when signing in).

### Personal and work accounts

JARVIS can manage several Google accounts at once — e.g. your personal Gmail and your work email.

1. In Google Cloud → **Google Auth Platform → Audience → Test users**, add the second address too.
2. In JARVIS: **Settings → Accounts → Add another Google account**, and pick the other account on Google's
   page ("Use another account" if needed).
3. Give each account a label (**personal**, **work**) and choose which is the **default**.

How it behaves:
- **Reading covers everything:** your calendar, inbox, unread count and free-time checks include every account;
  each event and email shows a small *work* / *personal* tag.
- **Replies and edits use the right account automatically:** answering a work email goes out from your work address;
  moving a work meeting changes the work calendar.
- **New emails and events use the default account** unless you say otherwise — *"email Dana from my work account"*,
  *"put it in my personal calendar"*.
- Remove an account any time with **Disconnect** next to it.

> **Work (Google Workspace) accounts:** some companies block apps their IT department hasn't approved. If Google says
> your administrator has blocked access, ask IT to allow it — or keep JARVIS on your personal account.

## 4. Start him

Double-click the **JARVIS** desktop icon. JARVIS starts quietly in the background (no console window) and the
dashboard opens in its own app window. Enter your access code once. Click the microphone (or **hold Space**) and talk.

- Closing the dashboard window does **not** stop JARVIS, so your phone stays connected. Click the icon again to
  reopen the window.
- To stop him: **Settings → System → Shut down JARVIS**.
- To start JARVIS with Windows: press `Win+R`, type `shell:startup`, and copy the desktop shortcut there.
- If anything misbehaves: **Settings → System → Diagnostics** shows the log (also saved in `data\jarvis.log`), or run
  **`JARVIS-debug.bat`** to start him with a visible console.

### Updating to a new version
No reinstalling. JARVIS updates himself and keeps your `.env`, projects, memory and Google sign-in:

- **In the app:** Settings → System → **Check for updates** → **Update & restart**. JARVIS also tells you when an update is
  available.
- **Or** double-click **`update.bat`** in the JARVIS folder.

The very first time, `update.bat` installs **Git** (a free tool JARVIS uses to download only what changed) if you
don't have it, then links your folder to GitHub. After that, updates take a few seconds.

### Where things are in Settings

The ⚙ Settings window has a **search box** (type e.g. *voice*, *model*, *work email*) and six tabs:

| Tab | What's in it |
|---|---|
| **Accounts** | Google accounts (personal / work), credentials |
| **You** | Your name, how he addresses you, background, working hours, Memory |
| **AI** | Brain and Live-call models, response speed, daily request limit, Claude agents (lead model, runs at once, approval wait) |
| **Voice** | Voice engine and accent, interrupting, "Hey JARVIS" wake word, hang-up phrases |
| **Automation** | Routines, PC control, approval before sending emails |
| **System** | Updates, Usage & free tier, Diagnostics, notifications, clear conversation, shut down |

**Save settings** stays at the bottom whichever tab you're on.

## 5. Connect your Android phone

### Recommended: Tailscale (works anywhere, real HTTPS so the microphone works)
1. Install **Tailscale** on your computer (https://tailscale.com/download) and on your phone (Play Store);
   sign in to both with the same account.
2. On the computer, in a terminal: `tailscale serve --bg 8765`
   It prints an address like `https://your-pc.tail1234.ts.net`.
3. On the phone open that address in **Chrome** → enter your access code → menu **⋮ → Add to Home screen /
   Install app**. You now have a JARVIS app icon on your phone, full-screen, with voice — from anywhere,
   privately (only your devices can reach it).

### Same Wi-Fi only (quick test)
Open `http://<your-computer-ip>:8765` on the phone (the console prints it). Typing works; the **microphone needs
HTTPS**, so for voice either use Tailscale (above), or in Chrome open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`,
add `http://<your-computer-ip>:8765`, enable, relaunch.
If Windows asks about the firewall the first time, allow **Private networks**.

## Live call mode (talk like a phone call)

Press the green **phone button** next to the microphone. JARVIS opens one continuous connection to **Gemini Live**:
your voice streams in while you speak, he answers in his own voice within about a second, and he can still check your
calendar, email and tasks mid-conversation. Press the red button to hang up.

- **Model:** the newest Live model your key offers (e.g. `gemini-3.1-flash-live-preview`), with older Live models
  as backup. The name is shown under the chat during a call.
- **Quota:** Live has its own quota, separate from the text models, so calls keep working when typed chat hits
  its free-tier limit.
- **Interrupting:** with speakers, JARVIS pauses your mic while he talks so he doesn't hear himself. With
  headphones, turn on *Settings → Voice → Live calls: interrupt JARVIS by speaking*. You can always tap the glowing
  core to cut him off.
- Typing during a call sends the text into the call. Everything said is saved to your chat history.
- On a phone the microphone needs the HTTPS (Tailscale) address, as for normal voice.

## 6. The voice (British accent)

Choose in **Settings → Voice**:

| Engine | Notes |
|---|---|
| **Gemini TTS** (default) | Uses your Gemini key; prompted to speak in a refined RP British accent. Try voices *Charon*, *Iapetus*, *Algenib*, *Sadaltager*. |
| **Microsoft neural en-GB** | `en-GB-RyanNeural` — the most consistently British butler voice, free, fast. |
| **Device voice** | Offline fallback; picks your device's UK English voice. |

If a voice engine fails, JARVIS automatically falls back to the device voice.
**Conversation mode** (the ↻ button next to the input): after he answers, he listens again automatically — a
hands-free back-and-forth.

---

## "Hey JARVIS" wake word

**Settings → Voice → Wake word → Listen on this PC for "Hey JARVIS"**. Say **"Hey JARVIS"** (or "Hi JARVIS") and he chimes and
opens a Live call in the JARVIS window. The first time you switch it on, JARVIS installs the wake-word engine
(openWakeWord, ~100 MB, a few minutes) — the setting shows its progress.

- **Private:** listening happens entirely on your PC with a small local model; no audio is sent anywhere until the
  call opens. It pauses during calls.
- **Sensitivity:** *Low* if he wakes up by accident, *High* if he doesn't hear you.
- **The JARVIS window must be open** (it can be in the background); the PC needs a microphone.
- **Phones:** Android doesn't let a web page listen in the background — on the phone, tap the green call button.

## Ending a call by voice

Say **"shut up"**, **"goodbye JARVIS"**, **"that's all JARVIS"** or **"thank you JARVIS"** and the Live call ends
immediately. Outside a call, saying or typing it just stops him talking. Edit the phrases in
**Settings → Voice → Ending a call by voice**. (A phrase only counts at the start or end of what you say, so
"book a hang-up meeting" won't end the call.)

## Routines

Your own trigger words that run steps on the PC **instantly, without using a Gemini request**:

- Just tell him: *"Create a routine: when I say **home**, minimise everything, open Spotify and say welcome home."*
- Or **Settings → Automation → Routines → + New routine**: a name, trigger phrases, and one step per line.
- Then say or type **"home"** (also "Jarvis, home" / "home please"). In Live calls he runs it when you say it.

Step forms: `minimize all` · `minimize <app>` · `close <app>` · `close all` · `maximize <app>` ·
`switch to <app>` · `open app <name>` · `open website <address>` · `open folder <name>` · `open file <name>` ·
`play/pause music` · `next track` · `previous track` · `volume up` · `volume down` · `mute` · `volume <0-100>` ·
`say <text>` · `wait <seconds>`

## Web search

Ask anything current — *"what's the weather in Tel Aviv tomorrow?"*, *"latest news about OpenAI"*, *"when does
Shufersal close tonight?"*, *"Arsenal result last night"*. JARVIS searches with **Google Search via Gemini** (answers
with sources). Where that isn't available — Google doesn't include it on the free tier for some models — he
automatically uses **DuckDuckGo** instead. He can also open a result and read the page for details. Each search uses
1 Gemini request (it shows as *Web search* on the Usage page).

## PC control (apps, files, media)

JARVIS can act on the computer he runs on — also when you ask from your phone:

| Say | What happens |
|---|---|
| "Open Spotify" / "open Chrome" / "open Word" | Launches the app (found by name in your Start menu) |
| "Open youtube.com" | Opens the site in your default browser |
| "Find my invoice from October" | Searches Desktop, Documents, Downloads, Pictures, Music, Videos and OneDrive |
| "Open Dana's client plan" / "open my KJ Fitness folder" | Opens the best-matching file or folder |
| "Pause the music", "next song", "volume up", "set the volume to 30%" | Media keys and volume (Spotify, YouTube, etc.) |
| "Minimise everything", "minimise Chrome", "close Spotify", "switch to Word", "maximise the invoice" | Window control — JARVIS's own window is never touched; "close all" asks first |

Safety: the file finder never runs programs or scripts (.exe, .bat, .ps1…) — apps open only through "open app".
Turn the whole feature off in **Settings → Automation → PC control**.

## Claude agents (supervised coding team)

JARVIS can put a team of **Claude** agents to work on your projects: they read and change code, run tests,
write docs and research — in the project's folder on your PC, or in the cloud on its GitHub repo. JARVIS is the
supervisor: you brief him (voice, chat or the **Agents** panel), a **lead agent** plans the job, hands pieces to
**specialists**, picks a model for each piece, checks the results and reports back. When a job needs expertise
the team lacks, the lead **creates a new specialist** itself, and for big jobs it can start **parallel runs**.

It runs on **Claude Code with your own Claude plan** (Pro, Max or Team) — no Anthropic API key and no API bill.
Agent work counts towards your plan's usage limits, like using Claude Code yourself.

### Set up (once, ~5 minutes)

1. Install Claude Code on the PC — in PowerShell:
   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```
   [Git for Windows](https://git-scm.com/downloads/win) is recommended (without it agents use PowerShell for commands).
2. Sign in with your Claude account — choose your **Claude subscription**, not the Console/API option:
   ```powershell
   claude auth login
   ```
3. In JARVIS: **Agents → Projects → Edit** on a project, pick its folder (**Browse…**), optionally add the GitHub
   repo (`owner/name`) for cloud runs, and choose how much freedom agents get.

The Agents panel shows **● Claude Code ready** when it's all working. (If you once set `ANTHROPIC_API_KEY` on
your PC, don't worry — JARVIS removes it when starting agents so nothing is billed to the API.)

### Using it

- **Voice or panel:** with *Control agents by voice & chat* on (Settings → AI), you can brief and approve agents by
  talking to JARVIS. Turn it off to save ~1,200 Gemini tokens per message and use the Agents panel only.
- **Assign work:** “Jarvis, get the agents to fix the checkout bug in Shop and add a test for it” — or **+ Assign**
  in the Agents panel (or 🤖 *Put agents on it* in a project's details). Leave *Who* on *Lead + team* and *Model* on
  *Let the lead decide*.
- **Watch:** each run shows what it's doing right now; tap it for the live log, the final report and a box to send
  a follow-up (“also update the README”). Follow-ups continue the same conversation. **Stop** ends a run.
- **Approve:** risky steps pause with **Allow / Always allow / Deny** (also on your phone, with a notification),
  or say “allow it”. *Always allow* remembers that kind of step (e.g. `npm test …`) for that project — remove
  remembered ones under Agents → Projects → Edit. A step nobody answers is skipped after 30 minutes (Settings → AI).
- **Results** are written into the project's progress log; things only you can do (logins, purchases, decisions)
  land on your to-do list.
- **Cloud runs** (Where → *In the cloud*) start a Claude Code cloud session for the GitHub repo; it keeps going when
  your PC is off. Open it from the run (claude.ai/code or the Claude app). Needs GitHub connected at claude.ai/code.

**How much freedom** (per project):

| Mode | File edits in the folder | Commands (tests, installs, git…) |
|---|---|---|
| Careful | ask you | ask you |
| Builder (default) | automatic | ask you |
| Autopilot | Claude's safety checker decides; risky ones still ask you | same |

Agents work only inside the project folder and are told never to push, deploy, publish, spend money or delete data
unless your brief says so. Keep projects in git so you can review and undo changes.

**The team:** starter specialists are *planner* (opus), *coder*, *tester*, *reviewer*, *writer* (sonnet) and
*researcher* (haiku). Edit them or add your own under **Agents → Team**; agents and JARVIS can add more. The lead
uses haiku for quick chores, sonnet for most coding and opus for hard problems, to stretch your usage limit; set
the lead's own model in Settings → AI → Claude agents (Opus by default).

## Using less (tokens & requests)

Every message to JARVIS costs at least one Gemini request, and each one re-sends his instructions, his tool list and
your recent conversation (roughly 5,000–10,000 tokens). Lookups add a request each. To keep usage down:

| Do this | Why it saves |
|---|---|
| **Use the dashboard for simple things** — tick off or add tasks, switch to-do views, read the calendar and inbox panels | No Gemini at all: the panels read Google directly |
| **Settings → Voice → Engine: Microsoft neural en-GB** (or turn off *Speak replies aloud*) | Saves 1–2 Gemini requests on every spoken reply — and it's very British |
| **Talk with Live calls** (green phone button) instead of the microphone button | One continuous call on Live's separate quota, no transcription or voice requests |
| **Settings → AI → Response speed: Fast** | Less "thinking" = fewer output tokens |
| **Settings → AI → Brain: a Flash-Lite model** for everyday use | Fastest and cheapest; keep the bigger model for heavy planning |
| **Clear the conversation now and then** (Settings → System) | Recent history is re-sent with every request; a long chat makes every message heavier |
| **Ask specific questions** — *"any emails from Dana today?"* rather than *"summarise my inbox"* | Fewer emails read = far fewer tokens |
| **Not using Claude agents by voice?** Settings → AI → Claude agents → untick *Control agents by voice & chat* | Removes the agent abilities from every request (~1,200 tokens each); the Agents panel still works |
| **Set a daily limit** (Settings → AI → Usage limit) | Hard stop so a busy day can't run away with your quota or bill |

What each action costs, roughly:

| Action | Gemini requests |
|---|---|
| Dashboard panels, task ticks, settings | 0 |
| Live call | 0 text requests (billed by minutes) |
| Simple typed question | 1 |
| Question needing lookups ("what's on today?") | 2–4 |
| Mic button with Gemini's voice | +1 (transcription) +1–2 (voice) |
| Briefing / Inbox summary / Plan my day / Prioritise | 3–6, and the most tokens |

Check your real numbers any time in **Settings → System → Usage & free tier**.

## Configuration (`.env`)

| Key | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | — | Required. |
| `JARVIS_ACCESS_CODE` | — | Passcode for the dashboard on every device. **Set it** — JARVIS can send your email. |
| `GEMINI_MODEL` | `gemini-flash-latest` | The brain. `gemini-pro-latest` is smarter but slower/pricier. If a model is unavailable JARVIS falls back automatically. |
| `GEMINI_FAST_MODEL` | `gemini-flash-lite-latest` | Voice transcription. |
| `GEMINI_TTS_MODEL` | `auto` | Picks the newest Gemini TTS model your key can use. |
| `HOST` / `PORT` | `0.0.0.0` / `8765` | `127.0.0.1` = this computer only. |
| `TIMEZONE` | system | IANA zone name. |
| `SSL_CERTFILE` / `SSL_KEYFILE` | — | Optional HTTPS without Tailscale. |

Settings such as your name, how he addresses you (“sir”, “ma'am”, your name), working hours, background about
you, and voice live in the dashboard's **Settings** panel.

## Privacy & security

- Everything runs on your computer. Your projects, tasks, memories and chat log are in `data/jarvis.db`;
  your Google token is `data/token.json`. Both are git-ignored — never share the `data` folder or `.env`.
- Text you send, and email/calendar content JARVIS reads to answer you, is sent to the Gemini API to process.
- The dashboard requires the access code; brute-force attempts are rate-limited.
- Claude agents send the code they work on to Anthropic (under your Claude account's terms), like using Claude
  Code yourself. They only work in folders you linked.
- To revoke Google access at any time: Settings → Accounts → Disconnect, and/or https://myaccount.google.com/permissions.

## Troubleshooting

| Problem | Fix |
|---|---|
| Red bar “JARVIS server is not running” | Start JARVIS from the desktop icon; the page reconnects by itself. If it keeps stopping, open `data\jarvis.log` (or run `JARVIS-debug.bat`) and look at the last lines. |
| “GEMINI_API_KEY missing” | Put the key in `.env`, then Settings → System → Shut down JARVIS and start him again. |
| “Google account is not connected” | Do step 3 (Settings → Accounts). |
| Upload says “Web application client” | You created the wrong client type — create a new one of type **Desktop app**. |
| `access_denied` / “app not verified” blocks sign-in | Add your Gmail as a **Test user** on the OAuth consent screen. |
| Microphone button does nothing on the phone | You're on plain `http://` — use Tailscale's `https://` address. |
| No sound on phone | Tap the screen once (browsers block audio until you interact), check media volume. |
| Gemini 429 / quota errors | Free-tier limit reached; wait a minute or enable billing in AI Studio. TTS has the tightest limits — switch voice to *Microsoft neural en-GB* to save quota. |
| Port 8765 in use | Change `PORT` in `.env`. |
| Agents panel: “Claude Code isn't installed” but it is | Settings → AI → Claude agents → paste the full path (e.g. `C:\Users\you\.local\bin\claude.exe`; find it with `where claude`). |
| Agent run “Usage limit” | Your Claude plan's limit was reached; send a follow-up after it resets to continue. |
| Agent run stopped after restarting JARVIS | Open it and send “continue” — it picks up the same conversation. |
| “Git is not installed” when updating | Double-click `update.bat` once — it installs Git — then try again. |

## Project layout

```
desktop.py            desktop app launcher (server + app window)
run_jarvis.py         server only (headless)
jarvis/agent.py       Gemini brain, persona, tool-calling loop, conversation memory
jarvis/tools.py       tool registry + approval gate for outward-facing actions
jarvis/google_services.py   Calendar & Gmail tools, OAuth
jarvis/projects.py    projects, tasks, progress log, long-term memory
jarvis/voice.py       Gemini transcription, British TTS (Gemini / Edge / device)
jarvis/server.py      FastAPI API + streaming chat
jarvis/claude_agents.py  Claude agents: projects ⇄ folders, team, runs (Claude Code), approvals
jarvis/agent_bridge.py   small MCP server Claude Code starts per run (approvals, new specialists, progress)
web/                  dashboard (HTML/CSS/JS, installable PWA)
data/                 your private data (git-ignored)
```

Adding a capability = write a Python function with a clear docstring and add it to `TOOL_FUNCS` in
`jarvis/tools.py`; Gemini picks it up automatically.
