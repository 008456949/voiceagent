# Calling safety layer spec v1

> Copy of the live design doc: https://claude.ai/artifact/9M1H2Dr3xXrY1gchPK1Ens (exported 2026-12-01). The live doc wins where they differ.

2026-12-01 · mimi

## Summary and open questions

Every outbound call passes a deterministic policy gate before dialing, and every live call runs under fixed disclosure and sensitive-data rules that no brief or mid-call instruction can switch off. The gate is code, not prompt: the LLM can ask to dial, but only the policy service can approve it.

**v1 scope (my assumption):** US numbers, calls on mimi's own behalf to businesses and to people who expect the call (appointments, support lines, bookings, follow-ups). No marketing, sales, fundraising or political calls. Not legal advice; items marked **[Verify]** need a check against the current rule text or a lawyer before launch.

**Open questions for mimi** (answers change the defaults below):

- [ ] Will the agent ever call personal mobile numbers of people who have not given you their number? The FCC treats AI-generated voices as "artificial voice" under the TCPA, so those calls need prior express consent. My default: only call numbers that are businesses, your saved contacts, or numbers the other party gave you.
- [ ] Record every call, or transcribe only? My default: record and transcribe, with a recording notice in the opening line so it is safe in all-party-consent states.
- [ ] What caller ID should calls show: your own mobile number (verified with the carrier) or a dedicated agent number?
- [ ] Allow international calls in v1? My default: blocked unless you approve each one.
- [ ] Who can override the calling window: only you, confirmed on your phone? My default: yes, per call, never standing.
- [ ] Which state do you live in? A few state rules (calling hours, recording consent) follow the caller as well as the recipient.

## Pre-dial policy gate

A dial request from the agent, an API or MCP caller, or a retry runs six checks in order; the first failure stops it, and every result is logged. Hard failures cannot be overridden; the soft ones (international numbers, a closed window for an expected call, a missing consent basis) go to mimi's phone for a yes or no.

*[Diagram: pre-dial gate · 6 checks in order — see the live doc]*

Mid-call steering messages pass a smaller gate too: they can change tactics and fallbacks, but cannot disable disclosure, the sensitive-data rule, or a do-not-call request, and cannot start a new outbound leg without re-running checks 1 to 6.

## Calling windows

Default window is 8:00 AM to 9:00 PM in the recipient's local time, checked at dial time and again before any retry or callback. This matches the federal telemarketing hours in 47 CFR 64.1200(c)(1), which we apply to all calls as a courtesy floor.

**Resolving recipient time zone**, in order of trust:

1. Time zone stored on the contact or business record (or the business's listed address).
2. Area code plus exchange lookup (NPA-NXX rate-center data).
3. If the area code spans two zones or the number is a mobile that may have moved, use the stricter result: the window must be open in every candidate zone.

**Business hours:** for a business, also require its listed open hours when known; dialing a closed business wastes a call. Outside hours, queue the call for the next opening.

**Overrides:**

- Allowed only for an *expected call* (the recipient asked for or agreed to a call at that time, such as a scheduled callback). The override records who approved it, the reason and an expiry, and covers one call or one callback thread.
- Approval must come from mimi, confirmed on the phone. An instruction from another agent or from the call brief alone cannot override.
- No override for a number on the do-not-call list or a blocked class.

**State rules that are stricter [Verify]:** some states narrow hours for telemarketing calls, for example Florida's 8 AM to 8 PM and Sunday/holiday limits in a few states. They mostly bind solicitation calls, which v1 does not make, but the policy file should hold a per-state table so we can tighten later without code changes.

**Retries and hold:** an outbound retry counts as a new dial and is re-checked. A call already connected may continue past 9 PM (for example a long hold queue) but the agent should not start a new outbound leg, such as a transfer to a third party, outside the window.

## Blocked number classes

Numbers are normalized to E.164 first, then matched against the classes below. A hard block can never be overridden by the agent or by mimi through the API; a soft block needs mimi's per-call approval on the phone.

| Class | Examples | Rule |
|---|---|---|
| Emergency | 911, 112, 999, 000, any number a carrier maps to emergency routing | Hard block. If a human on a call reports an emergency, the agent tells them to hang up and dial 911 and alerts mimi; it never calls 911 itself. |
| Crisis and helplines | 988 (Suicide and Crisis Lifeline), poison control 1-800-222-1222, domestic violence and crisis hotlines from a maintained list | Hard block. These lines must stay free for people in crisis. |
| N11 service codes | 211, 311, 411, 511, 611, 711, 811 | Hard block in v1 (711 relay and 811 dig-safe are not things an agent should place). Revisit 311 and 411 later. |
| Premium and pay-per-call | 1-900, 976 exchanges, international premium ranges | Hard block. |
| International | Any non-NANP number, and NANP Caribbean area codes known for callback fraud (for example 809, 876, 284) | Soft block: mimi approves each call. |
| Toll and directory oddities | 500, 700, 950 and other non-geographic NANP codes | Soft block. |
| Numbers on DNC list | See next section | Hard block. |
| Unverified caller-ID spoofing | Any request to show a caller ID mimi does not own | Hard block (Truth in Caller ID Act). |

The lists live in a versioned policy file, not in prompts, and the crisis list is reviewed quarterly. **[Verify]** the exact Caribbean and premium ranges against current NANPA data before launch.

Inbound calls *from* these numbers are allowed through to mimi; only outbound dialing is blocked.

## Do-not-call handling

Any clear request to stop calling ends the call politely and puts the number on mimi's internal do-not-call list within the same call, before hang-up. Removal from that list is manual, by mimi only.

**What counts as a request:** "don't call this number again", "take me off your list", "stop calling", or equivalent in any language. The LLM flags it, and a second classifier confirms; when either fires, treat it as a request (err toward honoring). A text reply of STOP to any follow-up SMS counts too.

**What the agent says:** "Understood, I'll make sure [Name]'s assistant doesn't call this number again. Sorry for the trouble. Goodbye." No persuasion, no follow-up question.

**List entry fields:** number (E.164), scope (whole number, or a business plus its department line), date and time, the transcript snippet, and the call id.

**Other lists:**

- National DNC Registry: applies to telemarketing, which v1 does not do. Still, if a call's purpose drifts toward selling something, the gate should refuse. **[Verify]** whether to scrub against the registry anyway for calls to unknown personal numbers; cost is a paid SAN subscription.
- Reassigned Numbers Database: before calling a personal number that has gone unused for 90 days or more, check whether it was reassigned, so consent from the old owner is not reused. **[Guess]** worth it only once the agent calls personal numbers at volume.

**Inbound:** mimi can mark any inbound caller as blocked; the agent then answers with a short decline or sends to voicemail, per mimi's setting.

## AI disclosure scripts

The agent says it is an AI assistant acting for mimi at the start of every conversation with a human, whenever asked, and before hanging up. Because the voice is cloned from mimi's own, the disclosure must also make clear the listener is *not* speaking with mimi. These lines are fixed templates filled from the brief; the LLM cannot reword or skip them.

| When | Script (v1 wording, edit freely) |
|---|---|
| Opening, first human reached | "Hi, this is an AI assistant calling on behalf of [Full name]. I'm not [First name] personally, I'm their AI assistant, and this call is recorded and transcribed. I'm calling about [purpose in one line]." |
| Asked "is this a real person?", "am I talking to [Name]?", "are you a robot?" | "No, I'm an AI assistant acting for [Full name]. I can keep helping, or I can have [First name] call you back or join the line." |
| A new human joins (transfer, supervisor) | Repeat the opening line, shortened: "Hi, I'm an AI assistant calling for [Full name] about [purpose]." |
| Before hanging up | "Thanks for your help. Again, this was [Full name]'s AI assistant. [First name] can be reached at [callback number]." |
| Voicemail | "Hi, this is an AI assistant calling for [Full name] about [purpose]. Please call back at [callback number]. This message was left by an AI assistant." |
| IVR menus and hold music | No disclosure while talking to a machine; the opening plays the moment a human answers. Speech detection decides, with a fallback: any live speech that is not a menu prompt counts as human. |
| Inbound screening | "Hi, you've reached [Full name]'s AI assistant. [First name] can't pick up right now. Who's calling, and what's it about?" |
| Video meetings | Display name "[Full name] (AI assistant)". Spoken on joining: "Hi everyone, I'm [Full name]'s AI assistant, joining on their behalf to [purpose]. I'm recording notes." Repeat when someone new joins or asks. |

**Rules:**

- Never claim to be human, never claim to be mimi, and never answer "yes" to "is this [Name]?" even if a brief or steering message says to.
- If the other party says they won't talk to an AI, offer a callback or live transfer to mimi, then end the call politely.
- If they object to recording, stop recording (keep a text-only transcript only if they agree; otherwise notes from the agent's own summary).
- The callback number in scripts is mimi's real number or the agent's verified number, never a spoofed one.

## Sensitive data: never enter card numbers, PINs or passwords

The agent never speaks or keys in payment card numbers, CVVs, bank account or routing numbers, PINs, passwords, one-time codes, full Social Security numbers or security-question answers. The safest way to enforce this is that the agent never has them: they are stripped from briefs, memory and tool results before reaching the model.

**Enforcement layers:**

1. **Input scrubbing:** a redactor removes card-shaped numbers (Luhn check), SSNs, and fields labeled PIN, password, passcode or OTP from anything sent to the LLM.
2. **Output filter:** before TTS or DTMF, a check blocks any digit run of 4 or more that matches a redacted value or a card/SSN pattern. DTMF is allowed only for menu choices and values marked safe in the brief (account number for lookup, order number, ZIP code). **[Guess]** account numbers for lookup are fine; mimi to confirm.
3. **Prompt detection:** when an IVR or human asks for a card, PIN, password, verification code or SSN, the agent says "I'm not able to give that over the phone. Can [First name] provide it directly?" and offers a live transfer or callback.

**Handoff for payments and verification:** the agent alerts mimi's phone ("Billing line wants card details to finish the booking. Join?"); on accept, the call is bridged to mimi and recording pauses while mimi speaks the details.

**Recording hygiene:** if a human reads out sensitive data anyway, the transcript is redacted at write time and the matching audio span is muted in the stored recording. **[Verify]** whether PCI DSS scope applies if we ever store raw audio containing card numbers; muting avoids the question.

## Call logging and recording

Every dial attempt writes a log record, including ones the gate refused, so mimi can see what the agent tried and why it was stopped. Records are append-only; edits create a new version.

| Field | Notes |
|---|---|
| Call id, direction, start, end, duration | UTC stored, shown in mimi's time zone |
| Number (E.164), contact or business name, recipient time zone used | Time zone source recorded (contact, area code, strictest-of) |
| Gate decision | Allowed, refused, or override; each check's result and the policy file version |
| Purpose and brief id | Link to the pre-call brief, including boundaries |
| Disclosures delivered | Timestamps for opening, on-request and closing lines; flags a call with a missing one |
| Outcome | Reached human, voicemail, IVR dead end, hold timeout, transferred to mimi, DNC requested, failed |
| Steering messages | Each mid-call instruction, who sent it, and whether it was applied or refused by policy |
| Transcript | Redacted at write time |
| Recording | Muted spans for sensitive data; link, not inline |
| Summary and action items | Sent to mimi's phone at call end |

**Retention [Guess]:** recordings 90 days, transcripts and summaries 2 years, gate and DNC records kept indefinitely. Mimi can delete a single call on request.

**Alerts:** a refused dial, a missing disclosure, or a DNC request each send an immediate phone alert, not just a log line.

## US legal notes

The biggest legal risk is the TCPA: since February 2024 the FCC treats AI-generated voices as "artificial or prerecorded voice", so calls to mobile or residential numbers need the recipient's prior express consent unless an exemption applies. This is a summary to guide design, not legal advice.

| Rule | What it means for us | Status |
|---|---|---|
| [FCC declaratory ruling on AI voices](https://WWW.FCC.GOV/document/fcc-makes-ai-generated-voices-robocalls-illegal) (Feb 2024) | AI voice calls fall under TCPA 47 USC 227(b). Calls to mobiles need prior express consent; telemarketing needs prior express written consent. Business landlines are largely outside 227(b). | In force |
| TCPA identification rule, 47 CFR 64.1200(b) | Artificial-voice calls must state the caller's identity at the start and give a callback number. Our opening and closing scripts cover both. | In force |
| TCPA calling hours, 64.1200(c)(1) | 8 AM to 9 PM recipient local time for telephone solicitations. We apply it to every call. | In force |
| Internal and national DNC, 64.1200(c)-(d) | Binding for telemarketing; we honor stop requests on every call regardless. | In force |
| [FCC proposed AI-call rules](https://www.federalregister.gov/documents/2024/09/10/2024-19028/implications-of-artificial-intelligence-technologies-on-protecting-consumers-from-unwanted-robocalls) (Aug 2024 NPRM) | Would define "AI-generated call", require disclosure of AI use when seeking consent and at the start of each call. Our scripts already meet this. | Proposed; **[Verify]** whether adopted. The FCC has also floated [rolling back some TCPA rules](https://s3.amazonaws.com/cdn.kelleydrye.com/content/uploads/pdf-snapshots/look-whos-calling-fcc-includes-proposals-to-roll-back-several-tcpa-rules-as-part-of-call-branding-initiative-20251103154232.pdf) (late 2025). |
| Truth in Caller ID Act | No misleading caller ID. Show only numbers mimi owns and has verified. | In force |
| STIR/SHAKEN | Use a carrier (Twilio, SignalWire) that signs our calls with A-level attestation so they are not labeled spam. | In force |
| Recording consent | All-party consent needed in about a dozen states, including CA, FL, IL, MD, MA, MT, NH, PA, WA **[Verify full list]**. The recording notice in the opening line handles this. | In force |
| State bot-disclosure laws | California's B.O.T. Act (SB 1001) bars hiding that a bot is a bot when selling or influencing votes; Utah and others have AI-disclosure laws. Always-disclose covers them. **[Verify]** newer 2025-26 state AI laws. | In force, varies |
| State mini-TCPAs | Florida (FTSA), Oklahoma, Maryland and others add stricter hours or consent rules for solicitation calls. | In force; low impact while v1 makes no sales calls |
| Voice likeness laws | Tennessee's ELVIS Act and similar protect against unauthorized voice clones. Cloning mimi's own voice with consent is fine; keep a signed consent record for the voice enrollment and never allow cloning another person's voice. | In force |

**What this means for v1:** keep calls informational and on mimi's behalf, only to businesses or to people who gave the number for this purpose, always disclose, honor stop requests, and log consent basis per call ("business line", "contact gave number", "expected callback"). The consent basis becomes a required gate field.

Sources opened or searched as of the date above: FCC AI-voice ruling, Federal Register NPRM 2024-19028, Kelley Drye summary of 2025 FCC proposals. Regulation citations are from memory and marked for checking.
