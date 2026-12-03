"""3GPP identities for Wi-Fi Calling, derived from the SIM's IMSI (TS 23.003).

Pure functions, so the derivation can be checked without a SIM or a network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# MCCs whose networks use 3-digit MNCs (North America and a few others).
# Everywhere else MNCs are 2 digits. A SIM's EF_AD says for sure; pass mnc_len then.
THREE_DIGIT_MNC_MCCS = frozenset(
    {"302", "310", "311", "312", "313", "314", "315", "316", "334", "338", "342", "344",
     "346", "348", "354", "356", "358", "360", "365", "376", "405", "708", "722", "732"}
)


@dataclass(frozen=True)
class CarrierIdentity:
    imsi: str
    mcc: str
    mnc: str  # always written 3 digits in 3GPP FQDNs (zero-padded)

    @property
    def epdg_fqdn(self) -> str:
        """The carrier's Wi-Fi Calling gateway name (TS 23.003 §19.4.2.9)."""
        return f"epdg.epc.mnc{self.mnc}.mcc{self.mcc}.pub.3gppnetwork.org"

    @property
    def ims_domain(self) -> str:
        """Home network domain used when the SIM has no ISIM app (TS 23.003 §13.2)."""
        return f"ims.mnc{self.mnc}.mcc{self.mcc}.3gppnetwork.org"

    @property
    def impi(self) -> str:
        """Private user identity (IMS login name) derived from the IMSI."""
        return f"{self.imsi}@{self.ims_domain}"

    @property
    def temp_impu(self) -> str:
        """Temporary public identity used for the first IMS registration."""
        return f"sip:{self.imsi}@{self.ims_domain}"

    @property
    def eap_aka_nai(self) -> str:
        """Identity sent to the ePDG in IKEv2 (EAP-AKA permanent identity, prefix 0)."""
        return f"0{self.imsi}@nai.epc.mnc{self.mnc}.mcc{self.mcc}.3gppnetwork.org"


def parse_imsi(imsi: str, mnc_len: int | None = None) -> CarrierIdentity:
    imsi = imsi.strip()
    if not re.fullmatch(r"\d{14,15}", imsi):
        raise ValueError("an IMSI is 14 or 15 digits")
    mcc = imsi[:3]
    if mnc_len is None:
        mnc_len = 3 if mcc in THREE_DIGIT_MNC_MCCS else 2
    if mnc_len not in (2, 3):
        raise ValueError("MNC length is 2 or 3")
    mnc = imsi[3 : 3 + mnc_len]
    return CarrierIdentity(imsi=imsi, mcc=mcc, mnc=mnc.zfill(3))
