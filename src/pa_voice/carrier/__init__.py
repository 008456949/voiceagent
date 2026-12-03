"""Carrier line: your real mobile number, run from your own server.

The carrier's own Wi-Fi Calling (VoWiFi) is done by an open-source gateway
(sysmocom's IMS-capable Asterisk, packaged by vowifi_gateway) on a home box
with the SIM in a USB smart-card reader. The SIM answers the network's
security challenges itself; its secret keys never leave the card. The agent
reaches that gateway over plain SIP, like any other line.

This package holds the pieces the agent needs around that gateway:
- identity: the 3GPP names (ePDG, IMS domain, user identities) built from the IMSI
- sim: a read-only SIM probe (reads IMSI/ICCID/apps; never authenticates)
- probe: is the gateway up (SIP OPTIONS) and does the carrier's ePDG resolve
"""
