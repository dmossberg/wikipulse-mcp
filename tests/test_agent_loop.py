"""Exercise the Anthropic agent loop end-to-end with a stubbed model (no network, no key)."""

from types import SimpleNamespace

from wikipulse_evals.agents import AnthropicAgent, MCPToolbox
from wikipulse_evals.connect import connect
from wikipulse_evals.graders import grade_agent
from wikipulse_evals.oracle import Oracle
from wikipulse_evals.suite import load_suite


class _Block(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in vars(self).items() if v is not None}


class FakeMessages:
    """Turn 1: call spiking_pages. Turn 2: read the tool result and answer."""

    def __init__(self):
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        usage = SimpleNamespace(input_tokens=100, output_tokens=20)
        if len(self.calls) == 1:
            assert {t["name"] for t in kw["tools"]} >= {"spiking_pages", "trending_pages"}
            use = _Block(type="tool_use", id="tu_1", name="spiking_pages", input={"window_minutes": 5})
            return SimpleNamespace(content=[use], usage=usage)
        result = kw["messages"][-1]["content"][0]
        assert result["type"] == "tool_result" and not result["is_error"]
        import json

        top = json.loads(result["content"])["pages"][0]
        text = f'Top spike.\n<answer>{{"wiki": "{top["wiki"]}", "title": "{top["title"]}"}}</answer>'
        return SimpleNamespace(content=[_Block(type="text", text=text)], usage=usage)


async def test_anthropic_loop_with_stub(fixture_path):
    agent = AnthropicAgent.__new__(AnthropicAgent)
    agent.client = SimpleNamespace(messages=FakeMessages())
    agent.model, agent.max_turns, agent.max_tokens, agent.name = "stub", 5, 512, "stub"
    task = next(t for t in load_suite("evals/suite.yaml").agent_tasks if t.id == "breaking_news_candidate")

    async with connect("inproc", fixture_path) as client:
        run = await agent.run(task, MCPToolbox(client))

    assert run.error is None and run.turns == 2 and run.input_tokens == 200
    assert run.answer == {"wiki": "enwiki", "title": "Volcano eruption 2026"}
    refs = {n: Oracle(fixture_path).call(r.tool, r.args) for n, r in task.refs.items()}
    assert grade_agent(task, run.answer, refs, [c.name for c in run.tool_calls])["pass"]


def test_claude_code_stream_parsing():
    from wikipulse_evals.agents import AgentRun, ClaudeCodeAgent

    events = [
        {"type": "system", "subtype": "init"},
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "id": "t1", "name": "mcp__wikipulse__edit_wars", "input": {}}]
            },
        },
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{}"}]}},
        {
            "type": "result",
            "num_turns": 2,
            "result": 'None.\n<answer>{"title": null, "reverts": null}</answer>',
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 7},
        },
    ]
    out = AgentRun()
    ClaudeCodeAgent._parse(ClaudeCodeAgent.__new__(ClaudeCodeAgent), events, out)
    assert [c.name for c in out.tool_calls] == ["edit_wars"] and not out.tool_calls[0].is_error
    assert out.answer == {"title": None, "reverts": None}
    assert (out.input_tokens, out.output_tokens, out.turns) == (100, 7, 2)
