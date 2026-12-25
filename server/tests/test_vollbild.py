"""Vollbildmeldung beim Ein- und Auslagern am Terminal."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.db import session_scope
from app.device import protocol as proto
from app.device import workflow
from app.device.hub import hub
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def gesendet(monkeypatch):
    liste: list[dict] = []

    async def send_to(device_id, message):
        liste.append(message)
        return True

    monkeypatch.setattr(hub, "send_to", send_to)
    return liste


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def _voll(gesendet):
    return [m["voll"] for m in gesendet if m.get("t") == "toast" and "voll" in m]


def test_auslagern_rot_zurueckbuchen_gruen(client, gesendet):
    name = f"Gulasch {uuid.uuid4().hex[:6]}"
    etikett = client.post("/api/labels", json={"name": name}).json()["labels"][0]
    sess = workflow.session_for(f"vb-{uuid.uuid4().hex[:6]}")

    async def scan():
        async with session_scope() as session:
            await workflow.on_scan(session, sess, etikett)

    _run(scan())
    aus = _voll(gesendet)[-1]
    assert aus["titel"] == "Ausgelagert" and aus["farbe"] == proto.FARBE_AUS
    assert aus["zeilen"][:2] == [name, etikett]
    # Aeltere Firmware kennt "voll" nicht und zeigt den Text.
    assert any(m.get("text") == f"{name} ausgelagert" for m in gesendet)

    _run(scan())
    ein = _voll(gesendet)[-1]
    assert ein["titel"] == "Eingelagert" and ein["farbe"] == proto.FARBE_EIN


@pytest.mark.parametrize("caps, erwartet", [({"vollbild"}, 1), (set(), 0), (None, 0)])
def test_einlagern_gruen_nur_mit_faehigkeit(client, gesendet, caps, erwartet):
    sess = workflow.session_for(f"vb-{uuid.uuid4().hex[:6]}")
    sess.caps = caps
    sess.location = "Keller"
    sess.erfasst()
    sess.draft = workflow.Draft(name="Käse", expiry_date="2030-05-01")

    async def speichern():
        async with session_scope() as session:
            await workflow._save_draft(session, sess)

    _run(speichern())
    assert sess.current == workflow.RESULT
    voll = _voll(gesendet)
    assert len(voll) == erwartet
    if voll:
        assert voll[0]["titel"] == "Eingelagert" and voll[0]["farbe"] == proto.FARBE_EIN
        assert voll[0]["zeilen"] == ["Käse", "MHD 01.05.2030", "Ort Keller"]
