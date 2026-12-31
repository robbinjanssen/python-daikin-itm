# pylint: disable=protected-access,redefined-outer-name
"""Decimal setpoints and limits: exact reads, a write's ways, the dialog's step."""

from __future__ import annotations

import dataclasses
import time
from typing import Any

import pytest

from daikin_itm import (
    ItmCommandError,
    NotOffered,
    SetpointOutOfRange,
    TempLimit,
    UnitStopped,
)
from daikin_itm.settings_dialog import NumberInput, split_thousandths

from .fake_itm import FakeITM
from .test_client import FakeClient, confirmed

STOPPED = "1:1-09"
RUNNING = "1:1-04"
ZONE = "Indoor units"


@pytest.fixture
def itm() -> FakeITM:
    """Return a simulated iTM; 1:1-04 runs at 23 (19-27), 1:1-09 is stopped."""
    return FakeITM()


def _sent(itm: FakeITM, screen: int, part: int) -> list[dict[str, Any]]:
    return [r for r in itm.requests if r["screen"] == screen and r["part"] == part]


def _entered(itm: FakeITM) -> list[list[int]]:
    """Return the setpoints typed into the settings dialog's number input."""
    return [r["array"] for r in _sent(itm, 7, 32) if r["event"] == 1]


async def test_exact_reads(itm: FakeITM) -> None:
    """The panel shows whole degrees; the list view and the dialog read exactly."""
    itm.units[1].setpoint = 20.5
    c = FakeClient(itm)
    assert (await c.fetch_units())[RUNNING].setpoint == 20
    assert (await c.fetch_unit(RUNNING)).setpoint == 20
    assert (await c.fetch_units(view="list"))[RUNNING].setpoint == 20.5
    itm.requests.clear()
    unit = await c.fetch_unit(RUNNING, exact_setpoint=True)
    assert unit.setpoint == 20.5
    assert unit.setpoint_range == tuple(range(19, 28))
    dialog = [
        (r["screen"], r["part"], r["event"])
        for r in itm.requests
        if r["screen"] in {4, 7}
    ]
    assert dialog == [(4, 17, 1), (7, 19, 1), (7, 23, 1), (7, 32, 2), (7, 6, 1)]
    assert itm.dialog is None
    assert itm.units[1].setpoint == 20.5
    assert itm.session is None


async def test_exact_read_of_a_point_without_setpoint(itm: FakeITM) -> None:
    """A ventilation unit has no setpoint to read: no dialog is opened."""
    c = FakeClient(itm, zone_path=("Building", "Ventilation"))
    unit = await c.fetch_unit("Vent 1", exact_setpoint=True)
    assert unit.setpoint is None
    assert not _sent(itm, 4, 17)


async def test_decimal_on_a_running_unit(itm: FakeITM) -> None:
    """A decimal goes through the dialog and is checked by an exact read."""
    c = FakeClient(itm)
    unit = confirmed(await c.set_setpoint(RUNNING, 21.5))
    assert unit.setpoint == 21.5
    assert itm.units[1].setpoint == 21.5
    assert [(r["dtype"], r["array"]) for r in _sent(itm, 7, 32) if r["event"] == 1] == [
        (16, [21, 500])
    ]
    assert not _sent(itm, 4, 11)
    assert (await c.fetch_unit(RUNNING)).setpoint == 21
    assert c.writes_sent == {RUNNING: 1}
    assert confirmed(await c.set_setpoint(RUNNING, 21.5)).setpoint == 21.5
    assert c.writes_sent == {RUNNING: 1}
    assert itm.session is None


async def test_decimal_on_a_stopped_unit(itm: FakeITM) -> None:
    """A stopped unit takes a decimal from the dialog and keeps it when started."""
    c = FakeClient(itm)
    with pytest.raises(UnitStopped):
        await c.set_setpoint(STOPPED, 20.5)
    assert not _sent(itm, 4, 17)
    unit = confirmed(await c.set_setpoint(STOPPED, 20.5, when_stopped="dialog"))
    assert (unit.setpoint, unit.running) == (20.5, False)
    assert _entered(itm) == [[20, 500]]
    started = confirmed(await c.apply(STOPPED, power=True))
    assert started.running
    assert (await c.fetch_unit(STOPPED, exact_setpoint=True)).setpoint == 20.5


async def test_whole_value_through_the_panel(itm: FakeITM) -> None:
    """A whole value the panel offers, on a running unit at another one: the panel."""
    c = FakeClient(itm)
    assert confirmed(await c.set_setpoint(RUNNING, 25.0)).setpoint == 25
    assert _sent(itm, 4, 11)
    assert not _sent(itm, 4, 17)
    assert itm.units[1].setpoint == 25


async def test_whole_value_the_panel_cannot_tell(itm: FakeITM) -> None:
    """At 21.5 the panel shows 21: 21 goes through the dialog and is read exactly."""
    itm.units[1].setpoint = 21.5
    c = FakeClient(itm)
    assert confirmed(await c.set_setpoint(RUNNING, 21)).setpoint == 21
    assert itm.units[1].setpoint == 21
    assert _entered(itm) == [[21, 0]]
    assert not _sent(itm, 4, 11)
    itm.requests.clear()
    assert confirmed(await c.set_setpoint(RUNNING, 21)).setpoint == 21
    assert not _sent(itm, 7, 5)
    assert not _entered(itm)
    assert c.writes_sent == {RUNNING: 1}


async def test_value_between_two_steps(itm: FakeITM) -> None:
    """A value that is not a multiple of the dialog's step is refused, not rounded."""
    c = FakeClient(itm)
    with pytest.raises(SetpointOutOfRange) as caught:
        await c.set_setpoint(RUNNING, 21.25)
    assert caught.value.step == 0.1
    assert (caught.value.allowed[0], caught.value.allowed[-1]) == (19, 27)
    assert "19-27 in steps of 0.1" in str(caught.value)
    assert [r["event"] for r in _sent(itm, 7, 32)] == [2]
    assert not _sent(itm, 7, 5)
    assert itm.dialog is None
    assert itm.units[1].setpoint == 23
    assert c.writes_sent == {}


async def test_a_step_of_half_a_degree(itm: FakeITM) -> None:
    """The dialog's step code counts: with 0.5, 21.3 is refused and 21.5 taken."""
    itm.units[1].setpoint_step = 3
    c = FakeClient(itm)
    with pytest.raises(SetpointOutOfRange) as caught:
        await c.set_setpoint(RUNNING, 21.3)
    assert caught.value.allowed[:3] == (19, 19.5, 20)
    assert caught.value.step == 0.5
    assert confirmed(await c.set_setpoint(RUNNING, 21.5)).setpoint == 21.5


async def test_apply_with_a_decimal(itm: FakeITM) -> None:
    """Apply compares the setpoint exactly and leaves out the one the unit has."""
    c = FakeClient(itm)
    unit = confirmed(await c.apply(RUNNING, mode="heat", setpoint=22.5))
    assert (unit.mode, unit.setpoint) == ("heat", 22.5)
    assert len(_sent(itm, 7, 5)) == 1
    assert confirmed(await c.apply(RUNNING, setpoint=22.5)).setpoint == 22.5
    assert c.writes_sent == {RUNNING: 1}
    itm.requests.clear()
    unit = confirmed(await c.apply(RUNNING, mode="cool", setpoint=22.5))
    assert (unit.mode, unit.setpoint) == ("cool", 22.5)
    assert not _entered(itm)
    assert [r["number"] for r in _sent(itm, 7, 19)][:2] == [1, 0]
    assert c.writes_sent == {RUNNING: 2}


async def test_unchecked_decimal_needs_an_exact_read(itm: FakeITM) -> None:
    """A dialog write without confirm is dropped only by a read that is exact."""
    itm.units[1].setpoint = 21.5
    c = FakeClient(itm)
    assert await c.set_setpoint(RUNNING, 21, confirm=False) is None
    assert (await c.fetch_unit(RUNNING)).setpoint == 21
    assert RUNNING in c._unconfirmed
    assert (await c.fetch_unit(RUNNING, exact_setpoint=True)).setpoint == 21
    assert not c._unconfirmed


async def test_decimal_in_one_login(itm: FakeITM) -> None:
    """The exact reads that check a decimal use the write's own login."""
    itm.latency_logins = 3
    c = FakeClient(itm)
    assert confirmed(await c.set_setpoint(RUNNING, 22.5)).setpoint == 22.5
    assert itm.logins == 1
    assert itm.session is None


async def test_zone_takes_whole_degrees(itm: FakeITM) -> None:
    """A zone's panel offers whole degrees: a decimal is refused before sending."""
    c = FakeClient(itm, zone_path=("Building",))
    with pytest.raises(NotOffered, match="whole degrees"):
        await c.set_zone_setpoint(ZONE, 21.5)
    assert not itm.requests
    assert await c.set_zone_setpoint(ZONE, 22.0) is not None
    assert all(u.setpoint == 22 for u in itm.units if u.running)


async def test_limits_with_decimals(itm: FakeITM) -> None:
    """Limits are written and read with decimals, in the number input's step."""
    c = FakeClient(itm)
    settings = await c.set_unit_settings(
        RUNNING, cool_limit=TempLimit(enabled=True, minimum=18.5, maximum=26.5)
    )
    assert settings is not None
    assert settings.cool_limit == TempLimit(enabled=True, minimum=18.5, maximum=26.5)
    assert itm.units[1].cool_limit == (True, 18.5, 26.5)
    answers = [r["array"] for r in _sent(itm, 7, 70) if r["event"] == 1]
    assert answers == [[26, 500], [18, 500]]
    listed = (await c.fetch_units(view="list"))[RUNNING]
    assert listed.cool_limit == (18.5, 26.5)
    read = await c.fetch_unit_settings(RUNNING)
    assert (read.cool_limit.minimum, read.cool_limit.maximum) == (18.5, 26.5)


async def test_limit_between_two_steps(itm: FakeITM) -> None:
    """A limit that is not a multiple of the input's step is refused, nothing saved."""
    c = FakeClient(itm)
    with pytest.raises(ItmCommandError, match=r"multiple of the iTM's step 0\.1"):
        await c.set_unit_settings(
            RUNNING, heat_limit=TempLimit(enabled=True, minimum=18.0, maximum=26.25)
        )
    assert [r["event"] for r in _sent(itm, 7, 70)] == [2]
    assert not _sent(itm, 7, 5)
    assert itm.dialog is None
    assert itm.units[1].heat_limit == (False, 16.0, 32.0)


async def test_zone_value_outside_its_panel(itm: FakeITM) -> None:
    """A zone's whole degree outside its panel: the panel's choices, no step."""
    c = FakeClient(itm, zone_path=("Building",))
    with pytest.raises(SetpointOutOfRange) as caught:
        await c.set_zone_setpoint(ZONE, 30)
    assert caught.value.allowed == (19, 20, 21, 22, 23, 24)
    assert caught.value.step is None
    assert "outside allowed range" in str(caught.value)


async def test_dialog_without_setpoint_reads_none(itm: FakeITM) -> None:
    """The exact read gives None for a dialog without a setpoint, and cancels it."""
    c = FakeClient(itm, zone_path=("Building", "Ventilation"))
    async with c._session() as s:
        await s.open_zone(c.zone_path)
        await s.select_by_name("Vent 1")
        assert await s.read_dialog_setpoint("Vent 1") is None
        assert not s.settings_open
    assert not _sent(itm, 7, 19)


def test_number_input_steps() -> None:
    """The values a number input takes: its range in its steps, or just the range."""
    d = NumberInput(7, 32, 2, 21.0, 16.05, 17.95, 0.1)
    assert (d.allowed()[0], d.allowed()[-1], len(d.allowed())) == (16.1, 17.9, 19)
    assert d.on_step(16.1)
    assert not d.on_step(16.15)
    unknown = dataclasses.replace(d, step=None)
    assert unknown.allowed() == (16.05, 17.95)
    assert unknown.on_step(16.15)


@pytest.mark.parametrize(
    ("value", "parts"),
    [
        (21.5, (21, 500)),
        (31.999999999999996, (32, 0)),
        (15.9 + 0.1, (16, 0)),
        (-2.5, (-2, -500)),
        (0.0, (0, 0)),
    ],
)
def test_split_thousandths(value: float, parts: tuple[int, int]) -> None:
    """A number is split into whole and thousandths after rounding the total."""
    assert split_thousandths(value) == parts


async def test_list_view_is_an_exact_read(itm: FakeITM) -> None:
    """The list view shows the exact setpoint: it drops a dialog write's check."""
    itm.units[1].setpoint = 21.5
    c = FakeClient(itm)
    assert await c.set_setpoint(RUNNING, 21, confirm=False) is None
    assert RUNNING in c._unconfirmed
    assert (await c.fetch_units(view="list"))[RUNNING].setpoint == 21
    assert not c._unconfirmed


async def test_stale_check_is_read_once(itm: FakeITM) -> None:
    """A check older than confirm_timeout doesn't hold the next write up.

    The setpoint moved meanwhile (a schedule): one read, a warning, and the
    next write goes on instead of waiting out confirm_timeout.
    """
    itm.units[1].setpoint = 21.5
    c = FakeClient(itm, confirm_timeout=2)
    assert await c.set_setpoint(RUNNING, 21, confirm=False) is None
    for _ in range(3):
        await c.fetch_points()
    assert RUNNING in c._unconfirmed
    c._unconfirmed[RUNNING].made -= 3  # type: ignore[attr-defined]
    itm.units[1].setpoint = 22.5
    sent = len(itm.requests)
    start = time.monotonic()
    assert confirmed(await c.set_power(RUNNING, on=False)).running is False
    assert time.monotonic() - start < 1.5
    assert len(itm.requests) - sent < 60
    assert not c._unconfirmed
