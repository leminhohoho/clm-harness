import asyncio
import json

import harness

from backend.executor import Executor, agent_env, truncate
from conftest import until


def ex(parts, timeout=30.0):
    return Executor(parts.agent, parts.notifier, parts.events, parts.metrics, timeout=timeout)


def meta(parts, jid):
    return json.loads((parts.hdir / "jobs" / str(jid) / "meta.json").read_text())


async def test_run_finishes_in_foreground_with_harness_injected(parts):
    (parts.hdir / "inbox/1").mkdir(parents=True)
    (parts.hdir / "inbox/1/message.json").write_text('{"id":1,"text":"t","ts":0,"attachments":[]}')
    e = ex(parts)
    out, _ = await e.run("import harness as h, os\nprint(h.inbox.unopened(), os.getcwd())\nraise SystemExit(2)")
    assert out.startswith("exit 2 · ")
    assert f"[1] {parts.agent.resolve()}" in out
    assert (parts.hdir / "runs/1.py").read_text().startswith("import harness")
    assert meta(parts, 1)["status"] == "finished" and meta(parts, 1)["exit"] == 2
    assert parts.metrics.snapshot()["runs"]["total"] == 1
    assert not parts.notifier.has_pending()
    assert (await e.run("print('second')"))[0].rstrip().endswith("\nsecond")
    assert (parts.hdir / "runs/2.py").exists()


async def test_run_reports_idle_when_the_code_calls_h_idle(parts):
    e = ex(parts)
    out, idle = await e.run("import harness as h, os\nprint(os.environ['HARNESS_RUN'])\nh.idle()")
    assert idle and out.rstrip().endswith("\n1") and (parts.hdir / "runs/1.idle").exists()
    assert (await e.run("print('busy')"))[1] is False


async def test_detached_run_is_not_idle_unless_it_called_h_idle_first(parts):
    e = ex(parts, timeout=1)
    assert (await e.run("import harness as h, time\ntime.sleep(2)\nh.idle()"))[1] is False
    assert (await e.run("import harness as h, time\nh.idle()\ntime.sleep(2)"))[1] is True


def test_truncate_keeps_head_and_tail():
    s = "a" * 6000 + "b" * 6000
    t = truncate(s)
    assert t.startswith("a" * 5000) and t.endswith("b" * 5000) and "2000 chars omitted" in t
    assert truncate("short") == "short"


async def test_long_run_detaches_then_notifies(parts):
    e = ex(parts, timeout=1.5)
    out, _ = await e.run("import time\nprint('started', flush=True)\ntime.sleep(3)\nprint('done')")
    assert out.startswith("detached as job #1 after 1.5s") and "started" in out
    assert meta(parts, 1)["detached"] is True
    assert parts.metrics.snapshot()["runs"]["detached"] == 1
    assert parts.metrics.snapshot()["runs"]["jobs_running"] == 1
    assert await until(parts.notifier.has_pending, tick=e.poll)
    assert parts.notifier.deliver()[0].startswith("[notify] job #1 finished · exit 0 · ")
    assert meta(parts, 1)["status"] == "finished"
    assert parts.metrics.snapshot()["runs"]["jobs_running"] == 0


async def test_cancelled_wait_detaches(parts):
    e = ex(parts)
    t = asyncio.create_task(e.run("import time; time.sleep(1.5)"))
    assert await until(lambda: (parts.hdir / "jobs/1/meta.json").exists())
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert meta(parts, 1)["detached"] is True
    assert await until(parts.notifier.has_pending, tick=e.poll)


async def test_spawned_job_is_discovered_and_notified(parts):
    e = ex(parts)
    jid = harness.spawn("exit 4")
    assert await until(parts.notifier.has_pending, tick=e.poll)
    assert parts.notifier.deliver() == [f"[notify] job #{jid} finished · exit 4 · 0s · log .harness/jobs/{jid}/out.log"]
    assert [u["status"] for u in parts.of("job_update")] == ["running", "finished"]


async def test_killed_job_is_not_notified(parts):
    e = ex(parts)
    jid = harness.spawn("sleep 30")
    e.poll()
    harness.kill(jid)
    assert await until(lambda: any(u["status"] == "killed" for u in parts.of("job_update")), tick=e.poll)
    assert not parts.notifier.has_pending()


async def test_deleted_job_folders_dont_break_polling(parts):
    import os, shutil, signal
    e = ex(parts)
    old = harness.spawn("sleep 30")
    e.poll()
    os.killpg(meta(parts, old)["pid"], signal.SIGTERM)
    shutil.rmtree(parts.hdir / "jobs")  # the agent wipes its own job history
    e.poll()
    assert [u["status"] for u in parts.of("job_update")] == ["running", "lost"]
    assert harness.spawn("exit 0") == old  # ids restart; the reused id is still discovered
    assert await until(parts.notifier.has_pending, tick=e.poll)



async def test_kill_all_kills_running_jobs(parts):
    import os
    e = ex(parts)
    jids = [harness.spawn("sleep 30"), harness.spawn("sleep 30")]
    e.poll()
    e.kill_all()
    assert [meta(parts, j)["status"] for j in jids] == ["killed", "killed"]

    def gone(pid):
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return True
        return False
    assert await until(lambda: all(gone(meta(parts, j)["pid"]) for j in jids))


async def test_startup_marks_dead_jobs_lost(parts):
    jd = parts.hdir / "jobs/3"
    jd.mkdir(parents=True)
    (jd / "meta.json").write_text(json.dumps({"id": 3, "cmd": "x", "kind": "spawn", "pid": 999999, "status": "running"}))
    e = ex(parts)
    e.startup()
    assert meta(parts, 3)["status"] == "lost"
    assert parts.notifier.deliver() == ["[notify] job #3 lost (backend restarted)"]


async def test_startup_adopts_live_foreground_run_as_detached(parts):
    e = ex(parts, timeout=0.5)
    await e.run("import time; time.sleep(1.5)")
    m = meta(parts, 1)
    (parts.hdir / "jobs/1/meta.json").write_text(json.dumps({**m, "detached": False}))
    e2 = ex(parts)
    e2.startup()
    assert meta(parts, 1)["detached"] is True
    assert await until(parts.notifier.has_pending, tick=e2.poll)




async def test_look_markers_survive_truncation(parts):
    from PIL import Image
    Image.new("RGB", (3000, 100)).save(parts.agent / "big.png")
    out, _ = await ex(parts).run("import harness as h\nprint('x' * 20000)\nh.look('big.png')\nprint('y' * 20000)")
    assert "chars omitted" in out and out.endswith("y\n[[IMAGE .harness/images/1.png]]")
    assert out.count("[[IMAGE") == 1


async def test_detached_job_markers_follow_finish_notification(parts):
    from PIL import Image
    Image.new("RGB", (10, 10)).save(parts.agent / "a.png")
    e = ex(parts, timeout=1.5)
    out, _ = await e.run("import harness as h, time\nh.look('a.png')\ntime.sleep(2.5)\nh.look('a.png')")
    assert out.endswith("[[IMAGE .harness/images/1.png]]")
    assert await until(parts.notifier.has_pending, tick=e.poll)
    note = parts.notifier.deliver()[0]
    assert note.startswith("[notify] job #1 finished") and note.endswith("out.log\n[[IMAGE .harness/images/2.png]]")


def test_agent_env_hides_docker_host_and_sets_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "ssh://x")
    env = agent_env(tmp_path / "p/.harness")
    assert "DOCKER_HOST" not in env and env["DATA_DIR"] == str(tmp_path)
