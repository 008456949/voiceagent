# PA voice agent — stage 1

An outbound phone call in your cloned voice, behind a pre-dial safety gate,
with fixed AI-assistant disclosures, a sensitive-data filter and a call log.
Runs with no accounts: calls go to a mock dialer until you turn real calls on.

Follows the design docs: *PA Voice Agent: Architecture v1* and *Calling safety layer spec v1*
(copies in `docs/`).

## Default stack: free and self-hosted

| Slot | Default | Cost | Optional swap |
|---|---|---|---|
| Telephony | `auto`: **your own phone over Bluetooth** (the box is its hands-free kit, so calls use your SIM and number) when it's in range; otherwise Pipecat's native SIP transport (baresip) with a cheap trunk showing your mobile number. More lines can be picked per call: **forward-and-merge** (the agent rings you, you merge in the business with your phone's own buttons, so they see your number), a spare phone with a Tello SIM, a rooted Android gateway. Missed calls forwarded by your carrier are answered with a fixed AI greeting. See [docs/phone-lines.md](docs/phone-lines.md) | Bluetooth free; SIP about $0.01/min out, about $1/mo for a DID | Twilio (`telephony = "twilio"`) |
| Speech to text | Moonshine, local ONNX on the CPU (MIT) | free | Whisper (GPU), Deepgram |
| Cloned voice | Kyutai Pocket TTS, CPU-only, cloned from a 10-30 s WAV of your voice | free | XTTS-v2 (GPU), ElevenLabs |
| LLM | Claude Haiku 5.5 | about $0.001 per call minute | Ollama (needs a GPU) |

Rough monthly cost for 20 ten-minute calls (200 minutes):

| Stack | Per month |
|---|---|
| Twilio + Deepgram + ElevenLabs + Haiku | about $42-145 |
| SIP trunk + Moonshine + Pocket TTS + Haiku, on a home machine | about $3-5 |
| Same, on a small VPS | about $13-25 |

Asterisk/FreeSWITCH, LiveKit SIP and jambonz/Fonoster were considered; for one user at low volume
they add a server to run without saving money. LiveKit stays the fallback if Pipecat's SIP
transport falls short.

Caveats: VoIP.ms asks for written authorization before AI or autodialer traffic. A mobile number
presented through a different carrier usually gets B or C STIR/SHAKEN attestation, so some calls
may show a spam label. Pocket TTS clone quality varies; ElevenLabs is the paid upgrade.
Over SIP the bot can only present the trunk account's caller ID, and the gate refuses any other.
Recording over SIP needs local capture, which is not wired yet.

### Free voice cloning, compared

| Model | Runs on | Fast enough for a live call | License | Verdict |
|---|---|---|---|---|
| **Pocket TTS** (Kyutai) | CPU | Yes, streams | MIT code, CC-BY 4.0 weights | Default: the only one that is real-time on a plain CPU |
| XTTS-v2 (Coqui, community-maintained fork) | GPU | Yes with a GPU, via its streaming server | Coqui Public Model License: non-commercial, fine for personal use | Wired in as `tts = "xtts"`; better clones, needs a GPU box |
| F5-TTS | GPU | Borderline: no native streaming, higher first-word delay | Code MIT, weights CC-BY-NC | Good quality, not wired in: too slow for turn-taking |
| Chatterbox (Resemble AI) | GPU recommended | Yes with a GPU | MIT | A strong alternative to XTTS if Pipecat adds a service |
| OpenVoice v2 | CPU or GPU | Yes | MIT | Converts tone over a base voice; weaker likeness |

Licenses and speeds are from the projects' own pages as of December 2026; check them before
relying on one. Whatever model you use, clone only your own voice, with your consent on file.

## Built on, not from scratch

| Need | Reused | What we wrote |
|---|---|---|
| Real-time voice loop, barge-in, VAD, turn-taking | **Pipecat 1.17** (BSD-2). `pipeline/bot.py` started as Pipecat's own CLI scaffold and was changed in place | Two guard processors around the LLM |
| Calling on your own phone (dial, answer, hang up, keypad tones) | Bluetooth hands-free (HFP) via **PipeWire 1.4's Telephony service** or **oFono**, both on oFono's D-Bus API; **dbus-fast** client | `bridge/telephony.py` (client), `bridge/transport.py` (a Pipecat transport over the call audio), `bridge/line.py` (inbound answering) |
| SIP calling (register, dial, RTP audio) | Pipecat `SIPTransport` / `SIPConnection` (baresip) | `server.make_sip_transport`, `server.Lines` |
| Twilio media streams (optional) | Pipecat `TwilioFrameSerializer` + `parse_telephony_websocket` | Reject streams for calls the gate never approved |
| STT / voice clone / LLM | Pipecat's Moonshine, Pocket TTS, Anthropic, Ollama, Deepgram and ElevenLabs services | `providers.py`: one-word swap per slot |
| Uninterruptible disclosure lines | Pipecat `TTSSpeakFrame(interruptible=False)` | Fixed templates in `safety/disclosure.py` |
| Graceful hang-up after the closing line | Pipecat `EndWorkerFrame` | `end_call` tool |
| E.164, number types, emergency and short codes, time zones | **Google libphonenumber** (`phonenumbers`) | Policy classes in `policy/numbers.py` |
| Placing the call | SIP dial-out, or the **Twilio Python SDK** (`calls.create` + `<Connect><Stream>`) | `dialers.py` |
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
  bridge/                   your own phone as a line over Bluetooth (PipeWire Telephony / oFono)
  dialers.py                LaunchDialer (lines: auto, bluetooth, sip), TwilioDialer, MockDialer
  service.py                control plane: gate -> approval -> dial; REST/CLI/MCP all call this
  server.py                 FastAPI: POST /calls, POST /approvals/{id}, GET /lines, GET /calls/{id}, WS /ws
  store.py                  SQLite: do-not-call list + append-only call log
```

## What a call does

1. `POST /calls` (or `pa-voice call`) runs the gate: normalize, blocked class, DNC, consent basis,
   8 AM to 9 PM recipient time (strictest zone when unsure), verified caller ID and a
   non-solicitation purpose, then daily and per-number limits. Hard blocks can't be overridden.
   Soft ones (international, missing consent basis, expected call outside the window) wait for
   the owner token at `POST /approvals/{id}`; an agent's API key can't approve.
2. The dialer places the call from your verified mobile number: over SIP the bot dials out through
   the trunk; with Twilio, media streams to `/ws`, which only accepts gate-approved calls.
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
pip install -e ".[dev]" --extra-index-url https://download.pytorch.org/whl/cpu   # CPU-only torch
pytest                                   # 131 tests (130 run, 1 needs local models), no accounts needed (PA_VOICE_TEST_LOCAL_MODELS=1 also loads the local models)

pa-voice check +12125551234 --purpose "reschedule my dentist appointment" --consent business_line
pa-voice call  +12125551234 --purpose "reschedule my dentist appointment" --consent business_line   # mock dialer
uvicorn pa_voice.server:app --port 7860
```

Real calls need `PA_VOICE_ALLOW_REAL_CALLS=1` and `ANTHROPIC_API_KEY` in `.env`, a 10-30 s WAV of
your own voice at `voice/mimi_reference.wav` (your consent on file; never committed), and an
always-on box (Raspberry Pi, mini PC, old laptop) or a small cloud server. Then any of:

- **Your own phone (free):** a Linux box with PipeWire 1.4+, your phone paired to it, and its
  address in `[bluetooth]`. Steps in [docs/phone-lines.md](docs/phone-lines.md).
- **Anywhere (SIP):** a VoIP.ms (or other trunk) sub-account with your mobile verified as its
  CallerID, the same number in `[sip] caller_id`, and `SIP_PASS` in `.env`. No public URL needed:
  the bot registers outbound. Forward unanswered calls from your mobile to the trunk's number.

Twilio instead: `telephony = "twilio"`, the Twilio keys, your mobile verified as a Twilio caller ID,
and a public `wss://` URL for `/ws`.

## Guesses to confirm (from the docs' open questions)

US only; America/Los_Angeles as your zone; record + transcribe with notice; international blocked
unless you approve each call; only you can override the window, per call; 30 calls/day, 3 per number;
30-minute max call; Haiku 5.5 for live turns. All are in `config/` and change without code edits.

## Not in stage 1

IVR/DTMF menus and hold-waiting (Pipecat's `IVRNavigator`), voicemail (Pipecat's `VoicemailDetector`
+ the scripted voicemail line, already written), live transfer, push alerts to your phone (alerts go
to the log for now), briefs from your calendar/notes, mid-call steering, MCP server, recording muting.
The DNC and identity detectors are regex for now; the spec's second LLM classifier comes later.
