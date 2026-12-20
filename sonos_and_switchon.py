#!/usr/bin/env python3

import logging
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from logging.handlers import RotatingFileHandler
from pathlib import Path

from soco import SoCo

URI = (
    "hls-radio://https://a.files.bbci.co.uk/ms6/live/"
    "3441A116-B12E-4D2F-ACA8-C1984642FA4B/audio/simulcast/hls/uk/"
    "sonos_high_abr/cfs/bbc_radio_three.m3u8"
)

TARGET_NAME = "Office"

SSDP_ADDR = "239.255.255.250"
SSDP_PORT = 1900
SEARCH_TARGET = "urn:schemas-upnp-org:device:ZonePlayer:1"

STOP_EVENT = threading.Event()

LOG_FILE = Path("/var/log/sonos_and_switchon/sonos_and_switchon.log")
MAX_BYTES = 1024 * 1024  # 1 MiB (use 1_000_000 for decimal 1 MB)
BACKUP_COUNT = 1          # 1 backup (.1) + active file = 2 log files total

logger = logging.getLogger(__name__)


def configure_logging(level: int = logging.INFO) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        filename=LOG_FILE,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)


def _handle_signal(signum: int, _frame) -> None:
    try:
        sig_name = signal.Signals(signum).name
    except ValueError:
        sig_name = str(signum)
    logger.info("Received %s, shutting down cleanly...", sig_name)
    STOP_EVENT.set()


def install_signal_handlers() -> None:
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)


def main() -> None:
    configure_logging()
    install_signal_handlers()

    while not STOP_EVENT.is_set():
        ip_addr = discover_sonos()
        if ip_addr is None or STOP_EVENT.is_set():
            break

        try:
            play_radio(ip_addr)
        except Exception as exc:
            if STOP_EVENT.is_set():
                break
            logger.exception("Failed to start playback on %s: %s", ip_addr, exc)
            STOP_EVENT.wait(5.0)
            continue

        ping_for_sonos_off(ip_addr)

    logger.info("Shutdown complete.")


def play_radio(ip_addr: str) -> None:
    sonos = SoCo(ip_addr)
    sonos.play_uri(URI)


def _get_player_name(location: str, timeout: float = 2.0) -> str:
    if not location.startswith(("http://", "https://")):
        return "Unknown"

    try:
        with urllib.request.urlopen(location, timeout=timeout) as resp:
            xml_data = resp.read()
        root = ET.fromstring(xml_data)
    except (urllib.error.URLError, TimeoutError, OSError, ET.ParseError) as exc:
        logger.debug("Failed to fetch/parse device XML from %s: %s", location, exc)
        return "Unknown"

    for tag_name in ("roomName", "friendlyName"):
        for elem in root.iter():
            if elem.tag.rsplit("}", 1)[-1] == tag_name and elem.text and elem.text.strip():
                return elem.text.strip()

    return "Unknown"


def discover_sonos(
    target_name: str = TARGET_NAME,
    poll_interval: float = 5.0,
    ssdp_timeout: float = 4.0,
) -> str | None:
    msearch_msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_ADDR}:{SSDP_PORT}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 3\r\n"
        f"ST: {SEARCH_TARGET}\r\n"
        "\r\n"
    ).encode("utf-8")

    target_folded = target_name.strip().casefold()

    while not STOP_EVENT.is_set():
        logger.info("Discover for sonos %s to turn on...", target_name)
        found_ips = set()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(min(ssdp_timeout, 1.0))

        try:
            sock.sendto(msearch_msg, (SSDP_ADDR, SSDP_PORT))
            deadline = time.monotonic() + ssdp_timeout

            while not STOP_EVENT.is_set() and time.monotonic() < deadline:
                try:
                    data, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue

                ip = addr[0]
                if ip in found_ips:
                    continue
                found_ips.add(ip)

                response = data.decode("utf-8", errors="ignore")
                location = "Unknown"
                for line in response.splitlines():
                    if line.upper().startswith("LOCATION:"):
                        location = line.split(":", 1)[1].strip()
                        break

                name = _get_player_name(location) if location != "Unknown" else "Unknown"
                logger.info("%s (%s)", name, ip)

                if name != "Unknown" and name.casefold() == target_folded:
                    logger.info("Found %s at %s", target_name, ip)
                    return ip
        except OSError as exc:
            if not STOP_EVENT.is_set():
                logger.warning("SSDP socket error: %s", exc)
        finally:
            sock.close()

        if STOP_EVENT.wait(poll_interval):
            break

    return None


def ping_for_sonos_off(ip_addr: str, misses_to_exit: int = 3, poll_interval: float = 5.0) -> None:
    missed = 0
    logger.info("Pinging for sonos %s to turn off...", ip_addr)

    while not STOP_EVENT.is_set():
        proc = subprocess.Popen(
            ["ping", "-c1", "-W2", ip_addr],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            while proc.poll() is None:
                if STOP_EVENT.wait(0.2):
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    return
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

        if proc.returncode == 0:
            missed = 0
        else:
            missed += 1

        if missed >= misses_to_exit:
            break

        if STOP_EVENT.wait(poll_interval):
            break


if __name__ == "__main__":
    main()
