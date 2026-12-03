# A deep bridge to your real phone number

Goal: the agent places and answers calls **on your real carrier number**
(Tello, which runs on T-Mobile's network, or any carrier), from a server at
home or in the cloud, whether your phone is an iPhone or an Android, with no
paid phone service, using open-source parts.

Researched 2026-12-03. Four deep routes were checked. One of them, the
carrier's own Wi-Fi Calling run from your own box, is now built into the agent
as a new line type called `carrier`. It has **not** been tried against a real
carrier or SIM: that needs your go-ahead (see "What needs your decision").

## The four routes at a glance

| | 1. Your SIM runs Wi-Fi Calling from a box at home | 2. Android app, no root | 3. Rooted Android as gateway | 4. Second SIM / same-number feature |
|---|---|---|---|---|
| Works for iPhone owners | **Yes** (the phone is not involved) | No | No | n/a |
| Works for Android owners | **Yes** | Partly (see below) | Yes, if the phone model supports it | n/a |
| Agent can run in the cloud | **Yes**, talks to the home box over the internet | No, needs a box wired to the phone | Yes, talks to the phone over the internet | n/a |
| Shows your real number | Yes | Yes | Yes | Would, if it existed |
| Open source and free | Yes. A USB SIM reader costs about $10–15 | Yes | Yes | No |
| Call quality and delay | Same as Wi-Fi Calling on a phone. Adds well under 0.1 s on a home network | Good, but tied to a cable | Good. Adds the phone's internet delay, around 0.05–0.15 s | n/a |
| Reliability | Medium. The carrier can change its Wi-Fi Calling setup at any time. T-Mobile US is **untested** with these tools | High, but limited | Medium. Depends on the phone model and Android updates | n/a |
| Carrier terms risk | **Highest**. Using your SIM outside a phone and presenting a phone serial number (IMEI) | Low | Low to medium (rooting, automated calls) | n/a |
| Catch | **While the box uses your SIM, your phone does not have your number** (one SIM, one place) | Android blocks apps from hearing or speaking into a carrier call | Needs a rooted phone; banking apps may stop working | Tello has no such feature; T-Mobile DIGITS is business-only now |

### 1. Your SIM runs the carrier's Wi-Fi Calling from a box at home (recommended, built)

Every US carrier now carries calls as internet voice (VoLTE at home, Wi-Fi
Calling elsewhere). Wi-Fi Calling is just a secure internet tunnel from the
phone to the carrier's gateway (the "ePDG"), unlocked by the SIM. Open-source
software can now do what the phone does:

- **sysmocom's IMS Asterisk** (the Osmocom project, published March 2025): a
  version of the Asterisk phone server that registers to a carrier's calling
  system with a SIM in a USB card reader. It makes and receives calls with no
  phone and no cell coverage.
- **vowifi_gateway** (MIT, `github.com/aalexr/vowifi_gateway`, built on
  `pagecat/vowifi_gateway`): packages that Asterisk (branch `vowifi/20.7.0`,
  on sysmocom's `20.7.0` and pjproject `2.14`) with a Wi-Fi Calling tunnel
  client into one container per SIM. It exposes the line as an ordinary SIP
  account (login is the SIM's IMSI), with SMS too. Reported working on Telus,
  EE (UK), Vodafone UK and DE, and Free (FR). **T-Mobile US is listed as
  untested.**
- **SWu-IKEv2** (`fasferraz/SWu-IKEv2`, Python): the tunnel client alone. It
  can get the SIM's answers from a card reader, a USB modem, or a small HTTPS
  service in front of the SIM (`fasferraz/USIM-https-server`), which lets the
  SIM sit at home while the tunnel runs elsewhere.
- **vowifi-go** (AGPL, 2026): a newer Go library covering the same ground,
  still marked unproven on real devices.

The SIM's secret key never leaves the card: the card answers each security
challenge itself, exactly as it does inside a phone. Nobody needs your key, and
the box can't copy your SIM.

**How the agent uses it.** The gateway runs on a small always-on box at home
(Raspberry Pi 4/5, mini PC, old laptop) with the SIM in a USB reader. The
agent, at home or in the cloud, signs in to the gateway over SIP. For the
agent it is just another line, so all the safety checks still apply before any
call. Inside the gateway, Asterisk converts the carrier's voice format (AMR)
to the one the agent speaks.

```
 agent (home or cloud) --SIP--> home box: vowifi_gateway --Wi-Fi Calling tunnel--> carrier
   pre-dial gate                 SIM in USB reader
```

**The big catch: one SIM, one place.** While the gateway is registered, the
carrier sees your number "on Wi-Fi Calling at the box". Your phone, without
that SIM, has no number and probably no mobile data. Ways to live with it:

- **Your number lives at home, your phone joins it as an app.** The gateway
  also accepts ordinary SIP apps (Linphone is free on iPhone and Android), so
  your phone rings through the gateway and calls out with your number. The
  phone needs its own data: Wi-Fi, or a cheap data-only eSIM. Texts arrive at
  the gateway too and would need forwarding to you.
- **Only while you're away from the phone.** Move the SIM to the reader when
  you want the agent working, and back to the phone after. Clunky.

An eSIM can't be put in a reader, so this route needs a **physical** SIM. Tello
sells both. Recent US iPhones are eSIM-only, which is fine here, because the
phone stops being the line anyway.

**Terms and legal risk.** This is the risky part, and it is your call.
- Carrier terms generally require service to be used on approved devices.
  Running Wi-Fi Calling from a computer is not an approved device. The most
  likely consequence is that the carrier blocks Wi-Fi Calling or suspends the
  line, which would hit your real number.
- The tunnel tells the carrier a phone serial number (IMEI). Using one that
  isn't the device in use is the part I'd be most careful with. Using your own
  old phone's IMEI is the least bad option, but it is still not the true device.
- Consumer plans also forbid automated or bulk calling. The agent's gate
  (calling hours, call caps, no cold sales calls) keeps usage person-like, but
  that is not permission.
- Wi-Fi Calling needs an emergency (E911) address on your account. The agent
  refuses 911 and crisis numbers at the gate, and the gateway does not make
  emergency calls, so **nobody should rely on this line for 911**.

### 2. Android companion app, no root (checked, not chosen)

What Android 14–16 lets a normal app do, as the default phone app
(InCallService), or with the CALL_PHONE and ANSWER_PHONE_CALLS permissions:
place, answer and end carrier calls, and send keypad tones. That part works.

What it does **not** allow: hearing the other person or speaking into the
call. The call-audio sources need a system-only permission, and Android 14's
new call-audio interception API (`getCallUplinkInjectionAudioTrack` /
`getCallDownlinkExtractionAudioRecord`) is also system-only
(`CALL_AUDIO_INTERCEPTION`). The only way around it is outside the phone: send
the call audio to a "headset" that is really a small computer (a Raspberry Pi
pretending to be a USB or Bluetooth headset). That is the Bluetooth bridge you
already turned down, with a cable, and it doesn't work for iPhone call control.

### 3. Rooted Android as the gateway (backup choice for Android owners)

With root, an app can be installed as a system app and get the call-audio
permission from route 2. That gives a real gateway: the phone keeps its SIM and
number, the agent in the cloud reaches it over the internet, and you can still
use the phone yourself. Open-source **gsm2sip** does this today on a few phones
(the project lists Poco X3 NFC, Pixel 7, Galaxy S4 Mini, S10e). Downsides:
rooting voids warranties and can break banking and payment apps, support
depends on the phone model's audio driver, Android updates can break it, and
there is no iPhone version. Carrier risk is lower than route 1, because to the
network it is a normal phone.

### 4. A second SIM or "number share" on the same number (not available)

- Tello: no multi-device or second-SIM feature.
- T-Mobile DIGITS (one number on several devices): the consumer version was
  wound down. What is left is a paid business product.
- Smartwatch "number share" uses an eSIM given through the carrier's
  device-activation service, and only to approved watches. Faking a watch is a
  terms breach with no upside over route 1.

## Why route 1

It is the only route that works the same for iPhone and Android owners and
lets the agent live in the cloud, with fully open-source parts and no monthly
fee. It reuses existing projects (sysmocom's Asterisk, vowifi_gateway)
instead of building a phone stack from scratch. Its risks are real: carrier
terms, untested on T-Mobile, one SIM in one place. So the plan tests it in a
private lab first, and then on your real SIM only if you say so.

If you have an Android phone and would rather keep the number on your phone,
route 3 is the fallback. The agent can reach a gsm2sip phone today as a SIP
line (see `docs/phone-lines.md`).

## What's built in the agent (this change)

- A new line type, **`carrier`**: the home gateway as a SIP account. It goes
  in `config/profile.toml` (example commented out in `profile.example.toml`).
  Its password is `CARRIER_SIP_PASS`, kept separate from the trunk's.
- `telephony = "auto"` now tries, in order: your phone over Bluetooth, then
  the carrier line, if its gateway answers, then a SIP trunk. All show your
  number. `telephony = "carrier"` uses only the carrier line.
- **Safety stays in front.** The same pre-dial gate runs for every call:
  calling hours, blocked emergency, crisis and premium numbers, do-not-call
  list, daily caps, and the logs. The carrier line can only show its own SIM's
  number, which must be in your verified list. One call at a time on the line.
  Real calls stay off unless `PA_VOICE_ALLOW_REAL_CALLS=1`.
- `GET /lines` reports the carrier line as ready only when the gateway answers
  a SIP ping.
- `pa-voice carrier-check`: a **read-only** check. It reads the SIM's IMSI,
  ICCID and apps through a USB reader (it never runs authentication, never
  touches the PIN, never writes), works out the carrier's Wi-Fi Calling gateway
  name, checks that the name resolves in DNS (nothing is sent to the carrier),
  and pings your own gateway box. Install `pip install -e '.[carrier]'` for
  reader support.
- Tests: 17 new, all offline (a fake SIM card, a fake gateway on a local port).

- Incoming calls: set `answer_incoming = true` on the carrier line and the
  agent keeps a standing sign-in at the gateway and answers calls that reach
  it, with the fixed AI greeting, and takes a message (the same code as the
  SIP line). Whether your SIP app rings first is set in the gateway.

## Testing without the carrier first (lab)

The whole chain can be proven with no carrier involved, using open-source
mobile-network software and a programmable test SIM (sysmocom sysmoISIM-SJA5,
about $15–20):

1. Open5GS (mobile core) + Kamailio IMS + pyHSS (subscriber database) +
   osmo-epdg (open-source Wi-Fi Calling gateway), all on one Linux box or VM.
2. Program the test SIM with a lab subscriber and a lab number.
3. Run vowifi_gateway against the lab gateway with that SIM in the reader.
4. Point the agent's `carrier` line at it and run the agent's normal test
   scenarios, calling a second lab subscriber.

This proves the agent, the gateway and the SIM handling end to end, with zero
carrier terms risk.

## What needs your decision

1. **Lab first, or straight to your SIM?** Lab first is recommended.
2. **Using your real Tello SIM in the reader.** This breaches typical carrier
   terms, and it takes the number off your phone while the box has the SIM.
   Nothing will touch your SIM or account until you explicitly say yes.
3. Which phone you carry (iPhone or Android) decides whether route 3 is a
   real fallback.

## Sources

- Osmocom / sysmocom: "Make VoWiFi calls from open source client using Asterisk" (2025-03-25), https://opencollective.com/osmocom/updates/make-vowifi-calls-from-open-source-client-using-asterisk
- Osmocom wiki, VoWiFi with Asterisk: https://osmocom.org/projects/foss-ims-client/wiki/VoWiFi_with_Asterisk
- vowifi_gateway: https://github.com/aalexr/vowifi_gateway ; LXC/Docker packaging: https://github.com/mosfaqur/vowifi
- SWu-IKEv2: https://fasferraz.github.io/SWu-IKEv2
- vowifi-go: https://pkg.go.dev/github.com/Starktomy/vowifi-go
- Osmocom ePDG (NLnet): https://nlnet.nl/project/Osmocom-ePDG/
- Open5GS + IMS how-to (APNIC, 2025): https://blog.apnic.net/2025/04/03/deploying-open-source-ims-and-mobile-core-networks-with-open5gs/
- Android TelecomManager / InCallService: https://developer.android.com/reference/android/telecom/TelecomManager.html
- AOSP third-party calling apps: https://source.android.com/docs/core/connect/third-party-call-apps
- T-Mobile DIGITS changes: https://www.phonearena.com/news/t-mobile-discontinues-proxy-by-digits_id170235
