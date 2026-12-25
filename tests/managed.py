"""Exercise the isolated adapter without importing or contacting a provider."""

import os
import secrets
from unittest.mock import patch

from charm_adapter_hermes.adapter import HermesAdapter


def check_managed():
    with patch.dict(os.environ, {
        "CHARM_METER_JOB": "1",
        "CHARM_HERMES_API_KEY": "job." + secrets.token_urlsafe(40),
        "CHARM_HERMES_BASE_URL": "https://runner.invalid/v1/meter",
        "CHARM_HERMES_MODEL": "small",
        "OPENROUTER_API_KEY": secrets.token_urlsafe(),
    }, clear=True):
        calls = []

        class Engine:
            def run_conversation(self, user_message):
                return {"response": "ok"}

        def factory(**kw):
            calls.append(kw)
            return Engine()

        adapter = HermesAdapter(factory)
        assert adapter.invoke({"query": "hello", "model": "different"})["status"] == "error"
        assert os.environ["CHARM_HERMES_MODEL"] == "small"
        assert not calls
        for patch_env, extra in [
            ({"CHARM_HERMES_BASE_URL": "http://runner.invalid/v1/meter"}, {}),
            ({"CHARM_HERMES_API_KEY": ""}, {}),
            ({}, {"base_url": "https://other.invalid"}),
        ]:
            with patch.dict(os.environ, patch_env):
                try:
                    adapter._build_agent_kwargs(extra)
                except ValueError:
                    continue
                raise AssertionError("Accepted conflicting managed settings")
        assert adapter.invoke({"query": "hello"})["status"] == "success"
        assert calls[0]["api_key"] == os.environ["CHARM_HERMES_API_KEY"]
        assert calls[0]["save_trajectories"] is False
        assert adapter.invoke({"query": "again"})["status"] == "error"
        assert len(calls) == 1


if __name__ == "__main__":
    check_managed()
