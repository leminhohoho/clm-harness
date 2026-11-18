import asyncio
import json
import time

import pytest

import harness as h
from backend.triggers import Triggers
from conftest import until


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


def make(parts, clock, **kw):
    return Triggers(parts.hdir, parts.agent, parts.notifier, parts.events, now=clock, **kw)


def notes(parts):
    return [e["text"] for e in parts.of("notification")]


def status(parts, i):
    return json.loads((parts.hdir / "triggers" / str(i) / "status.json").read_text())


async def test_at_fires_once(parts, clock):
    tr = make(parts, clock)
    i = h.at("6h", "check training loss")
    clock.t = h.triggers[-1]["created"]
    tr.poll()
    assert notes(parts) == [] and status(parts, i)["status"] == "active"
    clock.t += 6 * 3600 + 1
    tr.poll()
    tr.poll()
    assert notes(parts) == [f'[notify] trigger #{i} · "check training loss" · set 6h ago']
    assert status(parts, i)["status"] == "done"
    assert status(parts, i)["fires"] == 1 and parts.notifier.has_pending()
    assert parts.of("trigger_update")[-1] == {**parts.of("trigger_update")[-1], "id": i, "status": "done", "fires": 1}


async def test_every_with_start_fires_on_slots_and_skips_missed(parts, clock):
    tr = make(parts, clock)
    start = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(clock.t + 100))
    i = h.every("1d", "send daily summary", start=start)
    tr.poll()
    assert status(parts, i)["next"] == pytest.approx(int(clock.t) + 100, abs=1)
    first = status(parts, i)["next"]
    clock.t = first
    tr.poll()
    assert notes(parts) == [f'[notify] trigger #{i} · "send daily summary" · every 1d · fire #1']
    assert status(parts, i)["next"] == first + 86400
    clock.t = first + 3 * 86400 + 5  # three slots missed: fires once, next is the next future slot
    tr.poll()
    assert len(notes(parts)) == 2 and notes(parts)[-1].startswith(f'[notify] trigger #{i} · "send daily summary" · every 1d · fire #2 · late by 2d')
    assert status(parts, i)["next"] == first + 4 * 86400 and status(parts, i)["status"] == "active"


async def test_every_without_start_first_fires_one_interval_later(parts, clock):
    tr = make(parts, clock)
    clock.t = time.time()
    i = h.every("5m", "poll")
    tr.poll()
    clock.t += 299
    tr.poll()
    assert notes(parts) == []
    clock.t += 2
    tr.poll()
    assert len(notes(parts)) == 1


async def test_missed_while_down_fires_once_late(parts, clock):
    i = h.at("10m", "check")
    clock.t = h.triggers[-1]["created"]
    make(parts, clock).poll()  # backend saw it
    clock.t += 3600  # down for an hour
    tr = make(parts, clock)  # restart
    tr.poll()
    tr.poll()
    assert notes(parts) == [f'[notify] trigger #{i} · "check" · set 1h ago · late by 50m (backend was down)']


async def test_when_fires_on_condition(parts, clock):
    tr = make(parts, clock)
    i = h.when("test -f flag", "model ready", every="10s")
    tr.poll()  # first check runs at once
    clock.t += 11
    tr.poll()
    assert await until(lambda: status(parts, i)["last_exit"] == 1, tick=tr.poll)
    assert notes(parts) == []
    (parts.agent / "flag").touch()
    clock.t += 11
    tr.poll()
    assert await until(lambda: status(parts, i)["status"] == "done", tick=tr.poll)
    assert notes(parts) == [f'[notify] trigger #{i} · "model ready" · condition met (test -f flag)']


async def test_when_check_is_killed_after_timeout(parts, clock):
    tr = make(parts, clock, check_timeout=0.3)
    i = h.when("sleep 30", "never", every="10s")
    tr.poll()
    clock.t += 11
    t = time.time()
    tr.poll()
    assert await until(lambda: status(parts, i)["last_exit"] not in (None, 0), tick=tr.poll, timeout=5)
    assert time.time() - t < 3 and status(parts, i)["status"] == "active"


async def test_when_gives_up_at_deadline(parts, clock):
    tr = make(parts, clock)
    i = h.when("false", "model ready", every="5m", timeout="2d")
    clock.t = h.triggers[-1]["created"]
    tr.poll()
    clock.t += 2 * 86400 + 1
    tr.poll()
    assert status(parts, i)["status"] == "expired"
    assert notes(parts) == [f'[notify] trigger #{i} · "model ready" · gave up after 2d, condition never met']


async def test_cancel_by_agent_is_silent_and_by_user_notifies(parts, clock):
    tr = make(parts, clock)
    a, b = h.at("1h", "one"), h.every("5m", "two")
    tr.poll()
    h.cancel(a)
    (parts.hdir / "triggers" / str(b) / "cancelled").write_text("user")
    tr.poll()
    clock.t += 7200
    tr.poll()
    assert status(parts, a)["status"] == status(parts, b)["status"] == "cancelled"
    assert notes(parts) == [f'[notify] trigger #{b} · "two" · cancelled by user']
    assert [t["status"] for t in tr.list()] == ["cancelled", "cancelled"]


async def test_cancel_kills_inflight_check(parts, clock):
    tr = make(parts, clock)
    i = h.when("sleep 1; touch done", "x", every="10s")
    tr.poll()
    await asyncio.sleep(0.2)
    h.cancel(i)
    tr.poll()
    assert status(parts, i)["status"] == "cancelled" and not tr.procs
    await asyncio.sleep(1.5)
    assert not (parts.agent / "done").exists()


async def test_bad_trigger_logs_once_and_finished_are_skipped(parts, clock, caplog):
    tr = make(parts, clock)
    (parts.hdir / "triggers" / "7").mkdir(parents=True)
    (parts.hdir / "triggers" / "7" / "spec.json").write_text("{bad")
    i = h.at("1m", "once")
    clock.t += 3600
    for _ in range(3):
        tr.poll()
    assert len([r for r in caplog.records if "trigger" in r.getMessage()]) == 1
    assert status(parts, i)["status"] == "done"
    (parts.hdir / "triggers" / str(i) / "status.json").write_text(json.dumps(status(parts, i) | {"status": "active"}))
    tr.poll()
    assert len(notes(parts)) == 1  # finished trigger is not re-read


async def test_corrupted_and_deleted_folders_do_not_break_poll(parts, clock):
    tr = make(parts, clock)
    good = h.at("1m", "good")
    root = parts.hdir / "triggers"
    (root / "junk").mkdir()
    (root / "50").mkdir()  # no spec
    (root / "51").mkdir()
    (root / "51" / "spec.json").write_text("{bad")
    (root / "52").mkdir()
    (root / "52" / "spec.json").write_text('{"kind": "at"}')  # missing fields
    (root / "53").mkdir()
    (root / "53" / "spec.json").write_text("[1]")
    w = h.when("sleep 30", "gone", every="10s")
    tr.poll()
    (root / str(good) / "status.json").write_text("garbage")
    clock.t = json.loads((root / str(good) / "spec.json").read_text())["created"] + 60
    tr.poll()
    import shutil
    shutil.rmtree(root / str(w))
    tr.poll()
    assert notes(parts) == [f'[notify] trigger #{good} · "good" · set 1m ago']
    shutil.rmtree(root)
    tr.poll()
    root.write_text("not a dir")
    tr.poll()
