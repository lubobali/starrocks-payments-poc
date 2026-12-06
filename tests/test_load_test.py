"""The load tool's own logic (card 5.1): shapes, stats, the stub model. No cluster."""

import asyncio
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("load_test", ROOT / "scripts" / "load_test.py")
lt = importlib.util.module_from_spec(spec)
sys.modules["load_test"] = lt
spec.loader.exec_module(lt)


def test_300_distinct_agents():
    assert len(lt.AGENTS) == len(set(lt.AGENTS)) == 300
    assert lt.AGENTS[0] == "agent_0001" and lt.AGENTS[-1] == "agent_0300"


def test_steady_schedule_never_breaks_the_per_agent_budget():
    """Each agent at most `per_minute` questions in any 60 s window: the load stays inside the
    budget the chat backend enforces, so no question is rate-limited by design."""
    plan = lt.schedule(lt.AGENTS, 10, 300)
    by_agent: dict[str, list[float]] = {}
    for t, a in plan:
        by_agent.setdefault(a, []).append(t)
    assert len(by_agent) == 300
    for ts in by_agent.values():
        for i in range(len(ts)):
            assert sum(1 for x in ts[i:] if x < ts[i] + 60) <= 10
    assert 300 * 10 * 5 * 0.95 <= len(plan) <= 300 * 10 * 5  # close to the full budget
    assert plan == sorted(plan)


def test_schedule_spreads_agents_not_all_at_once():
    starts = Counter(round(t) for t, _ in lt.schedule(lt.AGENTS, 10, 60))
    assert max(starts.values()) < 100  # random phase: no second holds a third of the agents


def test_burst_is_every_agent_at_second_zero():
    assert lt.burst(lt.AGENTS[:2]) == [(0.0, "agent_0001"), (0.0, "agent_0002")]


def test_percentile_nearest_rank():
    xs = [float(i) for i in range(1, 101)]
    assert lt.percentile(xs, 50) == 50.0
    assert lt.percentile(xs, 95) == 95.0
    assert lt.percentile(xs, 99) == 99.0
    assert lt.percentile([3.0], 99) == 3.0
    assert lt.percentile([], 50) is None


def test_summary_counts_errors_as_calls():
    s = lt.summarize([0.1, 0.2], {"error": 2}, 2.0)
    assert s["calls"] == 4 and s["ok"] == 2 and s["errors"] == {"error": 2}
    assert s["per_second"] == 2.0


def test_five_business_questions_use_only_our_tools():
    import yaml

    spec = yaml.safe_load((ROOT / "mcp_server/tools.yaml").read_text())
    tools = {t["name"] for t in spec["tools"]}
    used = {name for _, plan in lt.QUESTIONS for name, _ in plan}
    assert len(lt.QUESTIONS) == 5 and used == tools


def test_agent_written_sql_reads_only_the_agents_own_views():
    for q in lt.AD_HOC:
        tables = set(re.findall(r"\b(?:FROM|JOIN)\s+([\w.]+)", q))
        assert tables and all(t.startswith("pp_secure.sv_my_") for t in tables), q


def test_stub_answer_copies_a_tool_value_so_the_number_check_passes():
    result = {"rows": [{"month": "2026-11", "commission": "$1,234.56"}]}
    assert lt.answer_from(result) == "Your commission is $1,234.56."
    assert lt.answer_from({"rows": [], "arguments": {"month": "2026-12"}}) == (
        "There is no data for 2026-12."
    )


def test_stub_model_follows_the_plan_spends_no_tokens_and_times_the_tool_round_trip():
    stub = lt.StubModel(model_seconds=0)
    q = lt.QUESTIONS[3][0] + " #7"  # two tools

    async def go():
        msgs = [{"role": "user", "content": q}]
        r1 = await stub.messages.create(messages=msgs)
        assert r1.stop_reason == "tool_use" and r1.content[0].name == "get_my_earnings_by_processor"
        msgs += [{"role": "assistant", "content": []},
                 {"role": "user", "content": [{"content": json.dumps({"rows": []})}]}]  # fmt: skip
        r2 = await stub.messages.create(messages=msgs)
        assert r2.content[0].name == "compare_my_months"
        last = json.dumps({"rows": [{"a": "$5.00"}]})
        msgs += [{"role": "assistant", "content": []},
                 {"role": "user", "content": [{"content": last}]}]  # fmt: skip
        r3 = await stub.messages.create(messages=msgs)
        assert r3.stop_reason == "end_turn" and r3.content[0].text == "Your a is $5.00."
        assert all(getattr(r.usage, k) == 0 for r in (r1, r2, r3) for k in vars(r.usage))

    asyncio.run(go())
    assert len(stub.tool_times) == 2


def test_results_are_git_ignored():
    assert "benchmarks/results/" in (ROOT / ".gitignore").read_text()


def test_query_queue_is_on_and_waits_less_than_the_tool_timeout():
    """Card 5.1: without the queue, query 101 of rg_agents is rejected. The wait must end before
    the MCP tool timeout, so a queued agent gets a clear error, not a hung call."""
    import yaml

    sql = (ROOT / "sql/12_resource_groups.sql").read_text()
    assert re.search(r"^SET GLOBAL enable_query_queue_select = true;", sql, re.M)
    assert re.search(r"^SET GLOBAL enable_group_level_query_queue = true;", sql, re.M)
    wait = int(re.search(r"^SET GLOBAL query_queue_pending_timeout_second = (\d+);", sql, re.M)[1])
    cfg = yaml.safe_load((ROOT / "mcp_server/agent.yaml").read_text())
    assert 0 < wait < cfg["budgets"]["tool_timeout_s"]
    queued = int(re.search(r"^SET GLOBAL query_queue_max_queued_queries = (\d+);", sql, re.M)[1])
    assert queued >= 300


def test_a_tool_error_is_counted_as_an_error_not_as_an_answer():
    """Reviewer finding: the stub's answer to an error passes the number check, so the chat calls
    it answered. The stub records it, and run_full counts the question as tool_error."""
    stub = lt.StubModel(model_seconds=0)
    q = lt.QUESTIONS[0][0] + " #1"

    async def go():
        msgs = [{"role": "user", "content": q}]
        await stub.messages.create(messages=msgs)
        err = json.dumps({"error": "x"})
        msgs += [{"role": "assistant", "content": []},
                 {"role": "user", "content": [{"content": err}]}]  # fmt: skip
        await stub.messages.create(messages=msgs)

    asyncio.run(go())
    assert q in stub.failed and len(stub.tool_errors) == 1 and stub.tool_times == []


def test_samplers_count_only_inside_the_measured_window():
    lt.WINDOW.clear()
    lt.WINDOW.update(start=10.0, end=20.0)
    assert lt.in_window([(5.0, 1.0), (10.0, 2.0), (15.0, 3.0), (25.0, 4.0)]) == [2.0, 3.0]
    lt.WINDOW.clear()
