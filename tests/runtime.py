"""Offline smoke test against installed packages and a disposable workspace."""

import json
import os
import tempfile
from importlib.metadata import distribution
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

from charm.core.loader import CharmLoader


def check_starter_model():
    factory = run_path("/starter/src/main.py")["create_agent"]
    with patch("run_agent.AIAgent") as agent, patch.dict(os.environ):
        for value in (None, ""):
            if value is None:
                os.environ.pop("CHARM_HERMES_MODEL", None)
            else:
                os.environ["CHARM_HERMES_MODEL"] = value
            factory()
            assert agent.call_args.kwargs["model"] == "openai/gpt-6.1-terra"
        os.environ["CHARM_HERMES_MODEL"] = "fixture/env"
        factory()
        assert agent.call_args.kwargs["model"] == "fixture/env"
        factory(model="fixture/explicit")
        assert agent.call_args.kwargs["model"] == "fixture/explicit"


def check(workspace):
    sdk = distribution("charmos")
    assert sdk.version == "0.6.1"
    # Release candidates can have the same package version but different daemon logic.
    source = json.loads(sdk.read_text("direct_url.json") or "{}")
    assert source.get("url", "").removesuffix(".git") == "https://github.com/charm-ai-labs/Charm"
    vcs = source["vcs_info"]
    assert vcs["vcs"] == "git" and vcs["commit_id"] == "e4c2c0e357d3fe38662bab751a4f1704337b517d"
    os.environ["CHARM_WORKSPACE_DIR"] = str(workspace)
    wrapper = CharmLoader.load("/starter")
    home = workspace / ".hermes"
    assert Path(os.environ["HERMES_HOME"]) == home

    from hermes_state import SessionDB
    from run_agent import AIAgent
    from tools.memory_tool import MemoryStore
    from tools.skills_tool import _find_all_skills

    assert callable(AIAgent.run_conversation)
    check_starter_model()
    from managed import check_managed
    check_managed()

    class Turn:
        suppress_status_output = False

        def run_conversation(self, user_message):
            assert self.suppress_status_output
            return self.result

    turn = Turn()
    wrapper.adapter.agent = turn
    for response in [
        {"failed": True, "final_response": "provider detail"},
        {"completed": False, "final_response": "provider detail"},
        {"interrupted": True},
        {"error": "provider detail"},
        {"final_response": " "},
        None,
    ]:
        turn.result = response
        streamed = list(wrapper.adapter.stream({"query": "ping"}))
        assert len(streamed) == 1
        for event in (wrapper.adapter.invoke({"query": "ping"}), streamed[0]):
            assert event["status"] == "error" and "provider detail" not in str(event)
    turn.result = {"completed": True, "final_response": "Pong"}
    expected = {"status": "success", "output": "Pong"}
    assert wrapper.adapter.invoke({"query": "ping"}) == expected
    assert list(wrapper.adapter.stream({"query": "ping"})) == [expected]

    db = SessionDB()
    db.create_session("probe", "cli")
    db.append_message("probe", "user", "Testing persistence")
    db.close()
    store = MemoryStore()
    store.load_from_disk()
    assert store.add("memory", "Favourite colour is blue")["success"]
    skill = home / "skills" / "probe" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: probe\ndescription: QA inspection\n---\nKeep this text.")

    assert (home / "state.db").is_file()
    db = SessionDB()
    assert db.get_messages("probe")[0]["content"] == "Testing persistence"
    db.close()
    restored = MemoryStore()
    restored.load_from_disk()
    assert "Favourite colour is blue" in restored.memory_entries
    assert any(row["name"] == "probe" for row in _find_all_skills())


with tempfile.TemporaryDirectory() as directory:
    check(Path(directory))
