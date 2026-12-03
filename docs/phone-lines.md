# Phone lines: your own number, anywhere

The agent can call on several **lines**. Each line shows one number, and the
pre-dial gate refuses any other (Truth in Caller ID). You pick a line per call,
or let `auto` pick the best ready line that shows your own mobile number.

| Line | What it is | Number shown | Works where | Cost |
|---|---|---|---|---|
| `phone` (Bluetooth) | Your own iPhone or Android, paired with the agent's always-on box like a car kit | Your number, from your own SIM | While your phone is within Bluetooth range of the box (about 10 m) | Free |
| a spare phone (Bluetooth) | An old phone with a second SIM (a Tello line, say) that **stays next to the box** | That SIM's number | Anywhere: the spare phone never leaves home | The SIM plan, e.g. $5/mo |
| `carrier` | **Your own SIM** in a USB card reader at home; an open-source gateway runs your carrier's Wi-Fi Calling with it ([deep-phone-bridge.md](deep-phone-bridge.md)) | Your number, from your own SIM | Anywhere, iPhone or Android owner; the agent can be in the cloud | Free (a $10–15 reader). Carrier terms risk; the number leaves your phone while the box has the SIM |
| `sip` | A SIP trunk account (VoIP.ms, Telnyx) on the box or a cloud server | Your mobile, once verified as the account's caller ID | Anywhere, no phone needed | About $1–3/mo |
| `merge` (forward-and-merge) | The agent rings **your** phone; you tap Add call, dial the business, tap Merge, press # | **Your number** (your phone placed the call) | Anywhere your phone has signal; any phone, no app, no root | Your plan's minutes + the SIP line ringing you |
| a rooted Android gateway (SIP) | A spare **rooted** Android with a SIM running the open-source **gsm2sip** app; the agent reaches it over SIP | That SIM's number | Anywhere: the spare phone sits on Wi-Fi and a charger | The SIM plan |

`auto` (the default) uses your own phone over Bluetooth when it is connected,
otherwise the SIP line. Both show your mobile number, so the person you call
sees the same number either way.

## The carrier-native bridge: forwarding in, merging out

This uses only features every carrier has, Tello included (call forwarding and
merging calls), so it works with any iPhone or Android, with no app and no root.

**Incoming:** set conditional forwarding once on your phone to the SIP line's
number ("forward when busy / no answer / unreachable"), and set
`answer_incoming = true` on that SIP line. Your phone rings first; calls you
miss go to the agent, which answers with the fixed AI greeting and takes a
message. On T-Mobile-network carriers like Tello the GSM codes are typically
`**61*<number>#` (no answer), `**67*<number>#` (busy) and `**62*<number>#`
(unreachable); check your carrier's help page. Recent iOS versions block
Shortcuts and links from dialing these codes, so on iPhone type them in the
Phone app once. Android automation apps can usually toggle them.

**Outgoing with your number:** ask for a call with `"line": "merge"`.

1. The pre-dial gate checks the business's number as for any call.
2. The agent rings your phone and tells you the number to add.
3. You tap **Add call**, dial it, then **Merge**.
4. When they answer, press **#** or say "go ahead". Until then nothing you say
   reaches the AI.
5. The agent gives the full AI disclosure, then handles the call. You stay on
   the line: mute yourself to just listen, or speak up to take over.

Limits: your phone is busy for the length of the call and uses your minutes;
the agent can't confirm which number you dialed (it logs the approved one);
if nobody merges within 3 minutes it hangs up.

## Choosing a line per call

```bash
curl -H "x-api-key: $PA_VOICE_API_KEY" http://box:7860/lines
# {"lines":[{"name":"phone","kind":"bluetooth","number":"+1415...","ready":true}, ...]}

curl -H "x-api-key: $PA_VOICE_API_KEY" -H 'content-type: application/json' \
  -d '{"to":"+12125551234","purpose":"reschedule my dentist appointment",
       "consent_basis":"business_line","line":"tello"}' http://box:7860/calls
```

Lines come from `config/profile.toml`: `[bluetooth]` becomes line `phone`,
`[sip]` becomes line `sip`, and you can add more:

```toml
[[lines]]
name = "tello"            # a spare Android or iPhone with a Tello SIM, kept by the box
kind = "bluetooth"
number = "+14155550111"   # must also be in [caller_id] verified
address = "11:22:33:44:55:66"

[[lines]]
name = "tello-gateway"    # the same SIM in a rooted Android running gsm2sip
kind = "sip"
number = "+14155550111"
domain = "pbx.home.lan"   # the SIP server gsm2sip registers with
user = "agent"
```

The agent takes one call at a time, whatever the line: speech recognition and
the cloned voice run on the box's CPU.

## Fully in the cloud, no phone at all

Run the server on a small cloud VM with `telephony = "sip"`. Outbound calls go
through the trunk and show your mobile number (verified with the trunk).
Incoming calls reach the agent through your carrier's conditional call
forwarding ("forward when busy / no answer / unreachable") to the trunk's
number. Your SIM, texts and bank codes stay on your phone.

**Tello and similar prepaid carriers do not give you SIP access** to your
number. Their Wi-Fi Calling can, however, be run outside a phone by open-source
software with the SIM in a card reader: that is the `carrier` line, explained
with its risks in [deep-phone-bridge.md](deep-phone-bridge.md). The two ways to put a
SIM's number in the cloud are a spare phone next to the box (Bluetooth) or a
rooted Android gateway (gsm2sip). Carrier business products that do this
(Verizon One Talk, T-Mobile DIGITS for business) are paid business plans.

## Setting up the Bluetooth line (Linux box)

1. Linux with **PipeWire 1.4 or newer** (check `pipewire --version`; Debian 13, Ubuntu 25.10, Fedora 42,
   Raspberry Pi OS based on Debian 13). PipeWire's Bluetooth Telephony service
   is on by default; it speaks oFono's D-Bus API on the session bus as
   `org.pipewire.Telephony`. On older systems, use oFono instead
   (`backend = "ofono"`).
2. Pair and trust the phone: `bluetoothctl`, then `scan on`, `pair <addr>`,
   `trust <addr>`, `connect <addr>`. On the phone, allow calls (and contacts
   only if you want) for this device.
3. Check: `busctl --user tree org.pipewire.Telephony` lists `/org/pipewire/Telephony/ag0`.
4. Put the address in `[bluetooth] address`, set `PA_VOICE_ALLOW_REAL_CALLS=1`,
   and run `uvicorn pa_voice.server:app`.
5. The box needs `pactl`, `parec` and `pacat` (package `pulseaudio-utils`; they
   talk to PipeWire through pipewire-pulse).

How it behaves:

- The agent only touches calls it placed or answered. Between agent calls it
  tells PipeWire to leave call audio on the handset (`RejectSCO`), so your own
  calls stay on your phone.
- With `answer_incoming = true`, your phone rings as normal; if you let it ring
  for `answer_after_seconds`, the agent answers with the fixed AI greeting and
  takes a message. If you pick up first, it does nothing.
- Keypad tones are sent as Bluetooth commands (`SendTones`), not as audio, so
  phone menus hear clean tones.

## Limits

- **Range:** Bluetooth reaches about 10 m indoors. Out of range, `auto` falls back to SIP.
- **One call at a time** per phone, and the agent never puts a live call on hold.
- **Audio quality:** Bluetooth calls are 16 kHz (mSBC) when the phone and the
  box's adapter support it, else 8 kHz, the same as a normal phone call. Some
  cheap USB adapters don't carry call audio at all; built-in Intel or Realtek
  adapters usually do.
- **The phone must stay connected:** iOS and Android may drop the hands-free
  link when the battery saver is on. Keep the spare phone on a charger.
- **iPhone:** works as a Bluetooth line (any phone does: hands-free calling is a
  standard every phone supports). An iPhone **cannot** be a standalone gateway:
  iOS gives apps no way to send audio into, or hear, a cellular call.
- **Android gateway (gsm2sip):** needs root (Magisk) and a supported phone
  (the project lists Poco X3 NFC, Pixel 7, Galaxy S4 Mini and S10e as working).
  Without root, Android apps can't put audio into a cellular call either.
- **USB modems** (Asterisk chan_dongle / chan_quectel) were rejected: US
  networks now carry calls only on 4G (VoLTE), and most modems can't make
  VoLTE calls on US carriers.
