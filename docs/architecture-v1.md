# PA Voice Agent: Architecture v1

> Copy of the live design doc: https://claude.ai/artifact/GDYgzN5FbSY8pEUN5DJ7Mb (exported 2026-12-01). The live doc wins where they differ. Since this was written the code's default stack changed to a SIP trunk + Moonshine + Pocket TTS + Claude Haiku to cut cost; see the README.

2026-12-01 · mimi

Build v1 as one Python service that runs a streaming voice pipeline per call (telephony in, STT, LLM, TTS in your cloned voice, telephony out), with a control plane in front of it for policy, briefs, steering and transfer. Start on Twilio + Deepgram + ElevenLabs + Claude, behind thin adapter interfaces so each piece can be swapped or self-hosted later. Expect roughly 700 to 1,100 ms from the other party stopping speaking to your voice starting, and roughly 8 to 15 cents per call minute.

## Summary and goals

v1 is done when the agent can place and receive a phone call, say who it is and that it is an AI, carry the conversation in your voice, navigate a phone menu, wait on hold, and hand the live call to your phone. Meetings come in v2.

**In v1**

- Outbound and inbound calls on your own mobile number (verified caller ID out, call forwarding in)
- One locked voice profile cloned from your sample, used for every utterance
- Barge-in, fillers, IVR menus by DTMF, hold-waiting with a max hold time
- Live transfer to your phone, on demand or when someone asks for you
- Pre-call brief, mid-call steering, tool calls while live
- Pre-dial policy checks, call log, transcript, recording, summary, push alert
- MCP server and REST + webhook API, plus a simple web view of live and past calls

**Not in v1**

- Joining Zoom, Meet or Teams (v2, via a meeting-bot provider; see open questions)
- Porting your mobile number to the provider (optional later step, only if forwarding falls short)
- Native mobile app (v1 uses push notifications and a mobile web page)

**Assumptions (guesses, please correct)**

- You are in the US and call US numbers. This drives the number type, the calling-window rules and the consent rules.
- Single user (you), so no multi-tenant auth beyond API keys.
- Cloud APIs are fine for v1; self-hosting is a later option, not a requirement.
- Volume is low: tens of calls a week, not thousands.

## System overview

Two halves: a call session that moves audio in real time, and a control plane that decides whether a call may happen, what it is for, and what changes mid-call.

*[Diagram: architecture · call session and control plane — see the live doc]*

A call starts at the API (from you or one of your agents), passes the pre-dial policy, gets a brief, and only then does the control plane ask Twilio to dial. During the call, steering and tool results flow from the control plane into the session, and the control plane sends alerts to your phone.

## Swappable modules

Every external dependency sits behind one small interface, chosen by config, so swapping a provider means writing one adapter and changing one line. The pipeline only ever sees 16 kHz mono PCM frames and text events; each telephony adapter converts to and from its own codec (Twilio sends 8 kHz mu-law).

| Module | Interface (streaming) | v1 adapter | Alternates to keep in mind |
|---|---|---|---|
| Telephony | `dial(to, from)`, `answer()`, audio in/out stream, `send_dtmf(digits)`, `transfer(to)`, `hangup()`, events: ringing, answered, dtmf, ended | Twilio Programmable Voice + Media Streams (WebSocket) | Telnyx, SignalWire, Vonage, raw SIP via LiveKit SIP or FreeSWITCH |
| Speech-to-text | push audio frames; emits partial and final transcripts, speech-start and end-of-turn events | Deepgram streaming (Nova-3 or Flux) | AssemblyAI Universal-Streaming, Speechmatics, self-hosted Whisper / faster-whisper |
| Voice (TTS + clone) | `speak(text_stream, voice_id)` returns audio frames; `cancel()` | ElevenLabs Flash v2.5 with an Instant or Professional voice clone | Cartesia Sonic, PlayHT, self-hosted XTTS / F5-TTS / Orpheus |
| LLM brain | chat with tools, token streaming | Claude Haiku for live turns, Claude Sonnet/Opus for briefs and summaries | OpenAI, Gemini, self-hosted Llama via vLLM |
| Turn detection | VAD + end-of-turn model on audio and partial text | Silero VAD + a semantic turn model (or Deepgram Flux end-of-turn) | LiveKit turn-detector, Pipecat smart-turn |
| Meetings (v2) | join(url), audio in/out, chat, participants | Recall.ai meeting bot | Self-run browser bots, Zoom/Teams SDKs |

**One voice lock.** The voice is a single `voice_profile` record (provider, voice id, model, stability and style settings) pinned in config. The session reads it once at call start and every TTS request carries it, so the voice cannot change mid-call. If the TTS provider fails, the call falls back to a short apology and transfer, never to a different stock voice.

**Framework.** Use [Pipecat](https://github.com/pipecat-ai/pipecat) (open source, Python) as the pipeline runtime. It already ships the adapters above, the interruption handling, and a Twilio serializer, so v1 writes policy and product, not audio plumbing. LiveKit Agents is the close second if you later want WebRTC rooms and SIP trunks from one stack.

## Real-time voice loop

The target is under 1 second from the end of their speech to the start of your voice, which is where calls stop feeling robotic. Every stage streams into the next, so the budget is the sum of first-token or first-byte times, not full durations. The numbers below are typical figures from provider docs and public benchmarks as I remember them, not measured on this stack yet.

| Stage | Typical latency (ms) | How to keep it low |
|---|---|---|
| Carrier + media stream, each way | 50 to 150 | Run the service in the same region as the Twilio edge (US East) |
| End-of-turn decision | 200 to 400 | Semantic turn model instead of a fixed 700 ms silence timer |
| STT final transcript | 100 to 300 | Streaming; act on the stable partial when the turn model fires |
| LLM first token | 250 to 500 | Small fast model for live turns, prompt caching on the brief, short replies |
| TTS first audio | 75 to 150 | Flash-class model, stream text in by sentence |
| **Total, mouth to ear** | **about 700 to 1,100** |  |

**Turn-taking and fillers.** When the turn model is confident the other side is done, the agent replies. If the LLM is going to call a tool or will be slow, it first speaks a short acknowledgement ("Sure, one moment") from a pre-rendered cache in your voice, so silence never passes about 1.5 seconds.

**Barge-in.** VAD runs on inbound audio the whole time the agent is speaking. Speech for more than about 250 ms (not a cough or "mm-hm") cancels TTS, flushes the outbound audio buffer at Twilio (`clear` message), and trims the agent's last message in the LLM history to what was actually played, so the model knows it was cut off.

**IVR and DTMF.** A classifier on each transcript decides whether the far end is a person, a phone menu, hold music, or voicemail. In menu mode the LLM gets a `press_keys(digits)` tool that sends DTMF over the telephony adapter, and a `say(text)` tool for speech menus. The guardrail layer blocks any DTMF or speech that matches a card number, PIN, SSN or password field, and the agent hands off to you instead.

**Hold-waiting.** In hold mode the agent goes silent, keeps STT running, and stops sending audio to the LLM to save cost. When a human voice returns ("Thanks for holding"), it re-discloses, resumes the brief, and alerts your phone. A `max_hold_minutes` setting per call (default 45, a guess) ends the wait and reports back.

**Voicemail.** If answering-machine detection fires, the agent waits for the beep and leaves a scripted message with the disclosure and a callback number.

## Phone integration

The agent uses your own mobile number by default. It can't run inside your phone's native cellular call (iOS and Android don't let apps tap or inject call audio), so the agent's calls run on a Twilio line that borrows your number in both directions. Your phone is then reached in three ways: a call bridged into the live conversation, push alerts, and a mobile web page for steering. No app install is needed for v1.

**Your number, both directions.**

- **Outbound:** verify your mobile number as a caller ID in Twilio (a one-time call with a code). The agent's calls then show your number, and callbacks ring your phone as normal.
- **Inbound:** set your carrier's conditional forwarding (no answer, busy, unreachable) to the agent's Twilio number, with a dial code on your phone. Calls ring you first, and the agent answers only what you miss. Full forwarding (agent answers everything) is a toggle away. Your SIM, SMS and 2FA codes stay on your carrier either way.
- **Later, optional:** port your number to Twilio so it lives there and rings your phone via the agent. This gives full control but moves your number off your carrier, so it waits until forwarding has proven not to be enough.
- **Catch:** carriers often give verified, non-native numbers a lower STIR/SHAKEN attestation, which can raise the chance of a "Spam likely" label on outbound calls (my understanding, worth testing early). The Twilio number stays as a fallback caller ID.

**Forwarding and bridge caveats.**

| Caveat | What happens | How v1 handles it |
|---|---|---|
| Ring delay on no-answer forwarding | Your phone rings out its timeout (often about 20 to 30 s, carrier-dependent) before the call reaches the agent, so the caller waits longer | Set the shortest timeout your carrier allows (many GSM carriers take 5 to 30 s in the dial code). Add a "busy" mode: an iOS Shortcut or Android shortcut switches to unconditional forwarding so the agent answers at once, and switches back later. The agent answers on the first ring and opens with the disclosure. |
| Your carrier voicemail racing the agent | Some carriers send unanswered calls to their voicemail instead of the forward | Setting conditional forwarding replaces carrier voicemail on most carriers. Check this on your carrier in milestone 3. |
| Which caller ID shows on a bridge back to you | Twilio lets a call that arrived on your Twilio number be passed on showing the original caller's number. Some carriers or SIP setups still show the Twilio number instead | Default: show the Twilio number, labelled "Agent" in your contacts, so you always know it's a handoff; the whisper says who is on the line. Option: pass through the original caller's number. Test both on your carrier. |
| A bridge call to you that you miss | With conditional forwarding on, the unanswered bridge leg could be forwarded back to the agent | The bridge leg times out at 15 s, shorter than your forwarding timeout, so your carrier never forwards it. As a backstop, the agent drops any forwarded call that matches an outstanding bridge leg. |
| Spam labels on outbound | Verified, non-native caller IDs can get a lower STIR/SHAKEN attestation | Test early; Twilio number with CNAM as fallback caller ID. |

**Live transfer.** On "transfer me" from you, or when the other party asks for you by name, the agent says "Let me connect you now" (wording from your profile), puts the far end on hold music, and dials your cell from the agent's Twilio number (so you can tell it apart from a normal call). Loop and caller-ID details are in the caveats table above. When you pick up, you hear a 10-second whisper summary (who, why, where it stands) and press 1 to join. The agent then drops out, or stays as a silent listener taking notes if you choose. If you don't answer within 15 seconds, the agent returns, apologises and offers a callback. This uses Twilio Conferences, so all three legs stay on Twilio and the original call is never dropped.

**Inbound and screening.** Calls forwarded from your number are answered with the disclosure and "Who's calling and what is it about?". The agent checks the caller against your contacts and rules: known VIPs get transferred straight away, routine callers get handled or a message taken, spam gets a polite end. With conditional forwarding, it only screens the calls you didn't pick up.

**Alerts.** The agent sends a push (via Pushover or ntfy, or SMS from the agent's number as a fallback) on four events: a human answers after hold, the call hits a snag that needs you, a transfer is ringing, and the call ends with a summary. Each alert links to the live call page.

**Context from your phone.** v1 reads contacts and calendar through Google APIs (or iCloud CardDAV/CalDAV) rather than from the handset. An iOS Shortcut can trigger "call X about Y" by posting to the REST API.

**Android and iOS.** Every v1 piece works the same on both, because nothing depends on the handset's OS:

| Piece | iOS | Android |
|---|---|---|
| Live transfer | Ordinary incoming call to your number | Same |
| Alerts | ntfy or Pushover app, or web push from the installed web app (iOS 16.4+) | ntfy or Pushover app, or web push from Chrome |
| Live call page and steering | Web app added to the Home Screen | Installed web app from Chrome |
| "Call X about Y" trigger | Shortcuts action posting to the REST API | Home-screen shortcut, or Tasker / HTTP Shortcuts posting to the REST API |
| Forward missed calls to the agent | Carrier conditional forwarding (set by dial code) | Carrier conditional forwarding, or Android's call-screening role in a native app later |

A native companion app, if needed later, would be one React Native or Flutter codebase for both. It would add one-tap answer of transfers (CallKit on iOS, ConnectionService on Android) and on-device contacts. Android allows more here (a native app can screen calls before they ring); iOS limits that to carrier forwarding.

## Briefs, steering and background work

Each call is driven by a structured brief, and steering edits that brief live rather than injecting free text, so the model always sees one current source of truth.

**Brief.** Before dialing, a larger model (Claude Sonnet) builds the brief from the request plus your notes, calendar, contacts and past call logs. You can approve it, or set calls of a given kind to auto-approve.

{\n  "objective": "Move dentist cleaning to a weekday morning in January",\n  "on_behalf_of": "Mimi",\n  "key_facts": ["Patient DOB on file", "Current appt Dec 14, 3pm"],\n  "settle_for": ["Any weekday before 11am", "A Saturday if no weekday"],\n  "boundaries": ["No new charges without asking me", "Do not share insurance ID"],\n  "escalate_if": ["They need a payment", "They ask for me directly"],\n  "max_hold_minutes": 30\n}

**Mid-call steering.** You (from the live call page, a push reply, or another agent over MCP) send an instruction such as "ask for morning slots instead". The control plane turns it into a patch on the brief, plus a short system note in the LLM context ("Update from Mimi: …"). It takes effect on the agent's next turn, without interrupting the current sentence. A `pause_and_ask` instruction makes the agent say "Let me check on that, one moment" and hold until you answer or a timeout.

**Background work.** Tools the LLM can call during the call run asynchronously. The agent keeps talking ("I'm checking my calendar now") while the tool runs, and the result arrives as a new event. v1 tools: `check_calendar`, `create_event`, `lookup_contact`, `search_notes`, `create_task`, `send_message_to_user`, and a generic `call_webhook` to trigger your own workflows. Anything with side effects outside reads can be marked "ask first" in the brief.

## Guardrails

All policy lives in one guard layer that every call and every outbound utterance passes through, so the LLM cannot talk its way around it. Rules are config, not prompt text.

**Pre-dial checks (a call is refused unless all pass)**

1. Number is valid E.164 and not on the blocklist: 911, 988, 112, 211, 311, 411, other N11 codes, 900 and 976 premium-rate prefixes, and international premium ranges.
2. Number is not on your internal do-not-call list. Anyone who says "don't call me again" is added automatically.
3. Recipient local time (from the number's area code, or the contact's saved time zone) is within 8:00 AM to 9:00 PM, unless the request carries `expected_call: true`.
4. Daily and per-number rate limits (guess: 30 calls a day, 3 to the same number) to stop runaway loops.
5. The brief exists and states who the call is for.

**In-call rules**

- **Disclosure.** The first sentence is fixed text, not generated: "Hi, this is Mimi's AI assistant calling about [purpose]." It repeats before hanging up and whenever someone asks if they're talking to a person or a bot. (Exact wording is set in your profile.)
- **Sensitive data.** The agent never speaks or keys card numbers, CVVs, PINs, passwords, SSNs or one-time codes. An output filter checks each TTS sentence and DTMF string against those patterns and against secrets you've marked, and blocks it. The agent says it will have you follow up, then alerts you.
- **Boundaries.** The brief's `boundaries` and `escalate_if` are checked by the guard layer on each turn, not just trusted to the prompt.
- **Kill switch.** One button on the live call page, plus an API call, ends or transfers any call at once.

**Logging.** Every call stores: request, brief, policy check result, timestamps, full transcript with speaker labels, tool calls, steering messages, outcome, action items, summary, and the recording if enabled. Retention defaults to 90 days (guess).

**Consent and law (not legal advice).** About a dozen US states, including California, require all parties to consent to recording. Safe default: the opening line says the call may be recorded, or recording stays off and only the transcript is kept. The FCC ruled in 2024 that AI-generated voices count as "artificial voice" under the TCPA, which matters for calls to cell phones without consent. Personal, one-off calls you'd make yourself are the lowest-risk case; this is worth a quick check with a lawyer before any volume.

## Interfaces: MCP and REST

The MCP server and the REST API are two thin skins over the same control-plane functions, so any agent of yours gets exactly the same powers and the same guardrails as the web view.

**MCP tools**

| Tool | What it does |
|---|---|
| `place_call(to, objective, settle_for?, boundaries?, when?)` | Runs policy checks, builds the brief, dials or schedules. Returns `call_id` |
| `get_call(call_id)` | Status, live transcript so far, outcome, summary |
| `steer_call(call_id, instruction)` | Mid-call instruction; patches the brief |
| `transfer_call(call_id, to?)` | Hand the live call to your phone (default) or another number |
| `end_call(call_id)` | Polite wrap-up with disclosure, then hang up |
| `list_calls(since?, status?)` | Recent calls with outcomes |
| `answer_agent_question(call_id, answer)` | Reply to a `pause_and_ask` |
| `update_rules(...)` | Calling windows, DNC list, VIP list (asks you to confirm) |

Transport: Streamable HTTP with an API key header, so Claude Desktop, Claude Code and other agents can all reach it.

**REST API**

- `POST /calls`, `GET /calls/{id}`, `POST /calls/{id}/steer`, `POST /calls/{id}/transfer`, `POST /calls/{id}/end`, `GET /calls/{id}/transcript`
- `GET/PUT /rules`, `GET/PUT /voice-profile`, `GET/PUT /contacts`
- `WS /calls/{id}/live` streams transcript and events to the web view

**Webhooks out** (signed with HMAC): `call.started`, `call.human_answered`, `call.needs_input`, `call.transfer_requested`, `call.completed` with summary and action items, `call.failed`.

## Recommended starting stack

Start fully managed and pay per minute: it is the fastest path to a working call, and every row can be swapped later. Prices are approximate, from memory of public list prices as of late 2026, and need checking before you commit.

| Layer | Pick | Approx. cost | Latency note | Why this one |
|---|---|---|---|---|
| Telephony | Twilio Voice + Media Streams + Conferences | ~$1.15/mo per US number; ~1.4¢/min outbound, ~0.9¢/min inbound, small extra for streams and conference legs | 50 to 150 ms each way | Best docs, DTMF, AMD, conferences for transfer; Pipecat support |
| STT | Deepgram streaming (Nova-3, or Flux for built-in turn detection) | ~0.5 to 0.8¢/min | ~150 to 300 ms to final | Fast, cheap, handles 8 kHz phone audio well |
| Voice clone + TTS | ElevenLabs Flash v2.5, Professional Voice Clone | $22 to $99/mo plan; ~4 to 6¢ per call minute at overage (agent talks ~40% of the time) | ~75 ms model time, 150 to 300 ms first byte over network | Closest match to your voice from a few minutes of audio |
| Live LLM | Claude Haiku 4.5 | ~1 to 3¢/min with prompt caching | ~300 to 500 ms first token | Fast, good tool use, follows rules |
| Brief + summary LLM | Claude Sonnet | ~2 to 5¢ per call | Not on the live path | Better reasoning for planning and summaries |
| Runtime | Pipecat on one container (Fly.io or Railway, US East) + Postgres + Redis | ~$15 to $40/mo | Co-locate near Twilio's US East edge | Small, cheap, easy to self-host later |
| Alerts | ntfy (self-hosted or ntfy.sh) or Pushover | Free to $5 one-time | Seconds | Works on iOS and Android |
| Meetings (v2) | Recall.ai | Per bot-hour (check pricing) | Adds ~100 to 200 ms | Joins Zoom, Meet and Teams with one API |

**All in:** about 8 to 15¢ per call minute plus about $40 to $140 a month fixed. Twenty 10-minute calls a month is roughly $16 to $30 of usage on top of the fixed costs (estimate).

**Cheaper or self-hosted path, later.** Telnyx for telephony (lower per-minute and own network), self-hosted faster-whisper on a GPU for STT, and an open TTS model (F5-TTS or similar) fine-tuned on your voice. This cuts usage to a few cents a minute but needs a GPU box (~$0.50 to $1/hr, or a home GPU) and noticeably more tuning to match ElevenLabs' quality and latency.

**Caller ID.** Outbound calls show your verified mobile number by default. Also register the Twilio fallback number with a business profile, STIR/SHAKEN attestation and CNAM, so it shows a name and is less likely to be labelled spam if your own number gets flagged.

## Build plan and open questions

Four milestones of roughly one to two weeks each get to a usable v1; each ends in something you can call and try.

1. **Talking skeleton.** Pipecat + Twilio + Deepgram + ElevenLabs + Haiku; outbound call to your own phone in your cloned voice with fixed disclosure and barge-in. Measure real latency here and replace the estimates above.
2. **Real errands.** Briefs, IVR/DTMF, hold-waiting, voicemail, pre-dial guard, sensitive-data filter, call log and summaries.
3. **Your phone in the loop.** Live transfer by conference, push alerts, live call page with steering, your number as caller ID, and screening of forwarded calls.
4. **Agent access.** MCP server, REST API, webhooks, background tools (calendar, contacts, notes, webhook).

v2 adds meetings (Recall.ai), optional number porting, and a native app if the web app falls short.

**Open questions for you**

- [ ] Which country are you in, and which countries will it call? (US assumed.)
- [ ] Which carrier is your mobile on? Conditional-forwarding codes and voicemail behaviour differ by carrier.
- [ ] Comfortable with cloud providers holding your voice clone and recordings, or is self-hosting a hard requirement from day one?
- [ ] Should calls be recorded, or transcripts only?
- [ ] Which calendar, contacts and notes do you use (Google, iCloud, Outlook, Notion)?
- [ ] Which meeting platforms matter most for v2: Zoom, Google Meet or Teams?
- [ ] Rough monthly budget and expected call volume?
- [ ] Do you want me to set up a GitHub repo and start milestone 1?
