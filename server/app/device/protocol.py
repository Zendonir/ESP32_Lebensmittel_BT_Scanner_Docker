"""Geraete-Protokoll (WebSocket, JSON, eine Nachricht pro Frame).

Leitgedanke: **das Geraet enthaelt keine Anwendungslogik.** Es meldet Ereignisse
(Scan, Tipp, Eingabe, Telemetrie) und rendert Bildschirme, die der Server
vollstaendig beschreibt. Damit ist ein UI-Umbau ein Server-Deploy und kein
OTA-Flash, und ein Geraeteneustart kostet nichts ausser der Reconnect-Zeit.

Geraet -> Server
    hello       {device_id, name, firmware, ip, has_printer}
    scan        {code, source: "ble"|"manual"}
    tap         {screen, item}
    input       {screen, value}
    back        {screen}
    telemetry   {heap, min_heap, psram, rssi, uptime, scanner: {...}}
    print_result{job, ok, error}
    offline     {items: [{code, age_s, loc}]}  ohne Verbindung gesammelte Scans;
                age_s = Sekunden seit dem Scan (-1 = unbekannt, nach Neustart)
    pong        {}

Server -> Geraet
    screen      siehe screen()
    toast       {text, level, voll?: {titel, farbe, zeilen, ms}}
                mit `voll` ueber den ganzen Bildschirm (Faehigkeit "vollbild");
                aeltere Firmware zeigt nur text
    beep        {pattern}   ok · scan · print · warn · error · ort (Lagerort waehlen)
    print       {job, chars, blocks}
    config      {brightness, beep, idle_seconds, scanner_minutes, label_prefix,
                 drucker (keiner|seriell|usb), usb_scanner}
    usbdruck    {job, teil, letzter, daten (Base64)} - Brother-Raster an USB
    offline_ack {n}         die ersten n gesammelten Scans sind verbucht
    ping        {}
    reboot      {}
    ota         {path, version, size, sha256}
"""

from __future__ import annotations

from typing import Any, Literal

from ..services.zeichen import latin1, latin1_tief

PROTOCOL_VERSION = 1

ScreenKind = Literal[
    "tiles", "list", "date", "number", "message", "confirm", "text", "keyboard",
    "home", "cards", "datepad",
]


def screen(
    *,
    screen_id: int,
    kind: ScreenKind,
    title: str,
    subtitle: str = "",
    lines: list[str] | None = None,
    items: list[dict] | None = None,
    buttons: list[dict] | None = None,
    value: Any = None,
    meta: dict | None = None,
    status: dict | None = None,
) -> dict:
    """Ein Bildschirm in geraeteunabhaengiger Form.

    `items`   : [{id, label, sub, color, badge}]  - Kacheln oder Listenzeilen.
                Ein Eintrag mit `header: true` ist eine nicht antippbare
                Gruppenueberschrift innerhalb einer `list`.
    `buttons` : [{id, label, style}]              - feste Fussleiste
    `value`   : Startwert fuer date/number/keyboard
    `meta`    : {min, max, step, unit, presets:[{id,label}], max_len}
                `max_len` begrenzt die Eingabe bei `keyboard` (Standard 40).
                Bei `home`  : {stats:[{label,value,color}], wifi, ble, battery}
                Bei `cards` : {cards:[{title,title_color,status,status_color,
                               lines:[...], button:{id,label,color}}]}
    """
    # Die Terminal-Schrift kennt nur Latin-1 - siehe services/zeichen.py.
    return latin1_tief({
        "t": "screen",
        "id": screen_id,
        "kind": kind,
        "title": title,
        "subtitle": subtitle,
        "lines": lines or [],
        "items": items or [],
        "buttons": buttons or [],
        "value": value,
        "meta": meta or {},
        "status": status or {},
    })


def toast(text: str, level: str = "info") -> dict:
    return {"t": "toast", "text": latin1(text), "level": level}


# Faehigkeit der Firmware: Meldung ueber den ganzen Bildschirm.
VOLLBILD = "vollbild"
FARBE_EIN = "#2E7D32"
FARBE_AUS = "#C62828"


def toast_voll(text: str, titel: str, farbe: str, zeilen: list[str], ms: int = 2500) -> dict:
    """Vollbildmeldung. Bewusst ein Merkmal am toast und kein neuer Typ: eine
    aeltere Firmware zeigt dann `text` als gewoehnliche Kurzmeldung."""
    return {**toast(text, "success"), "voll": latin1_tief({
        "titel": titel, "farbe": farbe, "zeilen": [z for z in zeilen if z], "ms": ms})}


def beep(pattern: str = "ok") -> dict:
    """pattern: ok | error | warn | scan | print"""
    return {"t": "beep", "pattern": pattern}


def print_job(job_id: int, rendered: dict, baud: int = 9600) -> dict:
    # Die Baudrate reist mit jedem Auftrag und nicht mit dem gespeicherten
    # Etikett: sie gehoert zur Leitung, nicht zum Inhalt. Ein Auftrag, der
    # vor dem Umstellen eingereiht wurde, geht so mit der neuen hinaus.
    return {
        "t": "print",
        "job": job_id,
        "chars": rendered.get("chars", 32),
        "baud": baud,
        "blocks": rendered.get("blocks", []),
    }


# Faehigkeit der Firmware: Brother-Raster an einen Drucker am USB-Anschluss.
USB_DRUCK = "usbdruck"


def usb_druck(job_id: int, teil: int, letzter: bool, daten_b64: str) -> dict:
    """Ein Stueck Brother-Raster fuer den Drucker am USB-Anschluss. Die Stuecke
    eines Auftrags kommen in Reihenfolge; nach dem letzten meldet die Firmware
    print_result. Teil 0 beginnt den Auftrag neu (Reconnect)."""
    return {"t": "usbdruck", "job": job_id, "teil": teil, "letzter": letzter, "daten": daten_b64}


def config(payload: dict) -> dict:
    return {"t": "config", **payload}


def ping() -> dict:
    return {"t": "ping"}


def reboot() -> dict:
    return {"t": "reboot"}


def ota(path: str, version: str, size: int, sha256: str) -> dict:
    """Aufforderung, sich neue Firmware beim Server abzuholen.

    Uebergeben wird bewusst nur der *Pfad*, nicht die vollstaendige URL: der
    Server kennt seine von aussen erreichbare Adresse nicht zuverlaessig (NAT,
    Reverse Proxy, mehrere Netze). Das Geraet setzt die URL aus dem Host und
    Port zusammen, unter dem es ohnehin schon mit dem Server spricht.
    """
    return {"t": "ota", "path": path, "version": version, "size": size, "sha256": sha256}


# Fruehere Fussleisten-Knoepfe. Es gibt keine Fussleiste mehr: Zurueck laeuft
# ueber das Wischen von links nach rechts und den Zurueck-Taster, Bestaetigen
# steht im jeweiligen Bildschirm selbst. Die Aktionen "back", "home", "ok" und
# "cancel" versteht on_tap() weiterhin - sie kommen jetzt nur aus der Geste
# bzw. aus Knoepfen im Bildschirminhalt.
