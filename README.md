# sonos_and_switchon
A Python program which detects a Sonos player coming on-line and then sets it to play a URL

This program uses SSDP to discover the Sonos zone-player and the Soco library to control it, a Connect Gen 1.  By using SSDP the program does not need to know the IP address of the player only its name which is hard-coded to `Office`.

The URL is hard-coded to `BBC Radio 3`.

When the playing has started the program pings the player on its discovered IP to determine if it is running or has been switched-off.

It is assumed that the program will write log files to `/var/log/sonos_and_switchon` (which must exist with the correct ownership and permissions) these are limited to 1MB max size and roll over with 1 backup.

Coded with assistance from Gemini
