# PA voice agent — stage 1

An outbound phone call in your cloned voice, behind a pre-dial safety gate,
with fixed AI-assistant disclosures, a sensitive-data filter and a call log.
Runs with no accounts: calls go to a mock dialer until you turn real calls on.

Follows the design docs: *PA Voice Agent: Architecture v1* and *Calling safety layer spec v1*.

## Built on, not from scratch

| Need | Reused | What we wrote |
|---|---|---|
| Real-time voice loop, barge-in, VAD, turn-taking | **Pipecat 1.17** (BSD-2). `pipeline/bot.py` started as Pipecat's own CLI scaffold (`pipecat init --bot-type telephony -t twilio -m cascade --stt deepgram_stt --llm anthropic_llm --tts elevenlabs_tts`) and was changed in place | Two guard processors around the LLM |
| Twilio media streams (mu-law, DTMF, hang-up) | Pipecat `TwilioFrameSerializer` + `parse_telephony_websocket` | Reject streams for calls the gate never approved |
| STT / voice clone / LLM | Pipecat's Deepgram, ElevenLabs and Anthropic services | `providers.py`: one-line swap per slot |
| Uninterruptible disclosure lines | Pipecat `TTSSpeakFrame(interruptible=False)` | Fixed templates in `safety/disclosure.py` |
| Graceful hang-up after the closing line | Pipecat `EndWorkerFrame` | `end_call` tool |
| E.164, number types, emergency and short codes, time zones | **Google libphonenumber** (`phonenumbers`) | Policy classes in `policy/numbers.py` |
| Placing the call | **Twilio Python SDK** (`calls.create` + `<Connect><Stream>`) | `dialers.py` |
| Testing frame flow without a call | Pipecat `pipecat.tests.utils.run_test` | Simulated calls in `tests/test_call_pipeline.py` |

Also considered: **LiveKit Agents** (strong, but SIP trunk + WebRTC rooms is more setup than v1 needs; it stays the fallback runtime), hosted platforms like **Vapi / Retell / Bland** (fast, but closed, per-minute markup, and the safety gate would live outside your code).

## Layout

```
config/policy.toml          versioned policy data: window, blocked lists, limits, consent bases
config/profile.example.toml owner, verified caller IDs, the one locked voice, providers
src/pa_voice/
  policy/numbers.py         classify numbers (libphonenumber)
  policy/gate.py            pre-dial gate: 6 checks from the spec + rate limits
  safety/disclosure.py      fixed disclosure lines + detectors (identity question, DNC, emergency)
  safety/sensitive.py       redaction, output filter, DTMF filter, "asks for card/PIN" detector
  pipeline/guards.py        InboundGuard / OutboundGuard (Pipecat FrameProcessors)
  pipeline/bot.py           the per-call pipeline (from the Pipecat scaffold)
  providers.py              swappable STT / TTS / LLM
  dialers.py                MockDialer (default), TwilioDialer
  service.py                control plane: gate -> approval -> dial; REST/CLI/MCP all call this
  server.py                 FastAPI: POST /calls, POST /approvals/{id}, GET /calls/{id}, WS /ws
  store.py                  SQLite: do-not-call list + append-only call log
```

## What a call does

1. `POST /calls` (or `pa-voice call`) runs the gate: normalize, blocked class, DNC, consent basis,
   8 AM to 9 PM recipient time (strictest zone when unsure), verified caller ID and a
   non-solicitation purpose, then daily and per-number limits. Hard blocks can't be overridden.
   Soft ones (international, missing consent basis, expected call outside the window) wait for
   the owner token at `POST /approvals/{id}`; an agent's API key can't approve.
2. The dialer places the call from your verified mobile number. Media streams to `/ws`, which
   only accepts streams for gate-approved calls.
3. When they answer ("Hello?"), or after 3 s of silence, the fixed opening plays: who it's for,
   that it's an AI and not you, that the call is recorded, and why it's calling.
4. Asked "are you a real person / is this Mimi?" it plays the fixed answer. If the LLM ever writes
   "yes, this is Mimi" or "I'm human", the sentence is replaced by that answer.
5. Card numbers, SSNs, PINs, passwords and codes are redacted before the LLM and blocked before
   TTS and the keypad. Requests for them get a fixed "Mimi will provide that directly" and a phone alert.
6. "Don't call me again" adds the number to the DNC list, plays the fixed acknowledgement and hangs up.
   An emergency report gets "hang up and dial 911", an alert, and a hang-up.
7. The LLM calls `end_call` when done; the fixed closing line (identity + callback number) plays and
   nothing after it. Every step lands in the append-only log.

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 104 tests, no accounts needed

pa-voice check +12125551234 --purpose "reschedule my dentist appointment" --consent business_line
pa-voice call  +12125551234 --purpose "reschedule my dentist appointment" --consent business_line   # mock dialer
uvicorn pa_voice.server:app --port 7860
```

Real calls need all of: `PA_VOICE_ALLOW_REAL_CALLS=1`, `telephony = "twilio"` in `config/profile.toml`,
the keys in `.env.example`, your mobile verified as a Twilio caller ID, a cloned voice id, and a public
`wss://` URL for `/ws` (ngrok in dev).

## Guesses to confirm (from the docs' open questions)

US only; America/Los_Angeles as your zone; record + transcribe with notice; international blocked
unless you approve each call; only you can override the window, per call; 30 calls/day, 3 per number;
30-minute max call; Haiku 5.5 for live turns. All are in `config/` and change without code edits.

## Not in stage 1

IVR/DTMF menus and hold-waiting (Pipecat's `IVRNavigator`), voicemail (Pipecat's `VoicemailDetector`
+ the scripted voicemail line, already written), live transfer, push alerts to your phone (alerts go
to the log for now), briefs from your calendar/notes, mid-call steering, MCP server, recording muting.
The DNC and identity detectors are regex for now; the spec's second LLM classifier comes later.
