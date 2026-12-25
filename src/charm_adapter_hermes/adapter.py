"""
Charm Adapter for Nous Research Hermes Agent.

This adapter bridges the Hermes AIAgent (https://github.com/NousResearch/hermes-agent)
to the Charm Cloud Runner, enabling Hermes agents to be published, executed,
and managed on the Charm platform.

Key integration points:
  - Redirects HERMES_HOME to CHARM_WORKSPACE_DIR for daemon-mode persistence
    (SQLite session DB, skills, memory all survive container restarts).
  - Bridges Hermes callbacks (stream_delta, tool_start/complete, thinking)
    to Charm's SSE emitter protocol so the Store frontend can render
    real-time token streaming, tool usage cards, and thinking indicators.
  - Runs AIAgent in quiet_mode to suppress TUI chrome that would corrupt
    the runner's structured stdout.

Usage in charm.yaml:
    runtime:
      adapter:
        type: "hermes"
        entry_point: "src.main:agent"
      lifecycle: "daemon"
"""

import logging
import os
import re
from urllib.parse import urlsplit
from collections.abc import Generator
from typing import Any

logger = logging.getLogger("charm.adapter.hermes")


class HermesAdapter:
    """Charm BaseAdapter-compatible wrapper around Hermes AIAgent.

    The adapter follows the same contract as charm.adapters.base.BaseAdapter
    but is distributed as a standalone pip package, registered via the
    ``[project.entry-points."charm.adapters"]`` mechanism in pyproject.toml.
    """

    def __init__(self, agent_instance: Any, config: Any | None = None):
        self.agent = agent_instance  # The user's AIAgent (or a factory)
        self.config = config
        self._hermes_home: str | None = None

        # Redirect Hermes data directory to Charm's persistent workspace
        # so SQLite session DBs, skills, and memory survive daemon restarts.
        self._setup_persistence()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _setup_persistence(self) -> None:
        """Point HERMES_HOME at the Charm workspace directory.

        In daemon mode the runner sets CHARM_WORKSPACE_DIR to a persistent
        mount (``/workspace/{user_id}/{agent_id}/daemon_shared``).  Hermes
        stores all durable state under ``HERMES_HOME`` (default ~/.hermes),
        including:
          - state.db (SQLite + FTS5 conversation history)
          - skills/ (auto-generated skills)
          - memories/ (user model, context)

        Redirecting HERMES_HOME ensures everything lands on persistent
        storage instead of the ephemeral container filesystem.
        """
        workspace = os.getenv("CHARM_WORKSPACE_DIR", "")
        if workspace:
            hermes_home = os.path.join(workspace, ".hermes")
            os.makedirs(hermes_home, exist_ok=True)
            os.environ["HERMES_HOME"] = hermes_home
            self._hermes_home = hermes_home
            logger.info("HERMES_HOME → %s (Charm persistent workspace)", hermes_home)

    # ------------------------------------------------------------------
    # Agent instantiation helpers
    # ------------------------------------------------------------------

    def _ensure_agent(self) -> Any:
        """Lazily instantiate the AIAgent if a factory/class was provided."""
        if os.getenv("CHARM_METER_JOB") == "1":
            # One fresh factory per foreground job. Never reuse a pre-bound
            # client, a saved provider, or the key from another conversation.
            if not callable(self.agent) or hasattr(self.agent, "run_conversation"):
                raise ValueError("A managed job requires a fresh agent factory")
        if callable(self.agent) and not hasattr(self.agent, "run_conversation"):
            logger.debug("Auto-instantiating Hermes AIAgent from factory…")
            provider_config = getattr(self.config, "provider_config", {}) if self.config else {}
            kwargs = self._build_agent_kwargs(provider_config)
            self.agent = self.agent(**kwargs)
        # Quiet mode alone still prints provider diagnostics to Charm's stdout.
        if hasattr(self.agent, "suppress_status_output"):
            self.agent.suppress_status_output = True
        return self.agent

    def _build_agent_kwargs(self, provider_config: dict[str, Any]) -> dict[str, Any]:
        """Build constructor kwargs from Charm environment + user config.

        When the user provides a raw AIAgent class (not an instance), we
        construct it here with the right quiet_mode and provider settings
        pulled from Charm environment variables.
        """
        kwargs: dict[str, Any] = {
            "quiet_mode": True,
        }

        if os.getenv("CHARM_METER_JOB") == "1":
            model = os.getenv("CHARM_HERMES_MODEL", "")
            key = os.getenv("CHARM_HERMES_API_KEY", "")
            origin = os.getenv("CHARM_HERMES_BASE_URL", "")
            endpoint = urlsplit(origin)
            if (
                not re.fullmatch(r"job\.[A-Za-z0-9_-]{54}", key)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model)
                or not endpoint.hostname or endpoint.username is not None or endpoint.port not in (443, None)
                or origin != f"https://{endpoint.netloc}/v1/meter"
                or provider_config
            ):
                raise ValueError("Invalid or conflicting foreground grant")
            return {**kwargs, "model": model, "api_key": key, "base_url": origin,
                    "save_trajectories": False}

        # Model / provider from Charm env (set by the runner from charm.yaml keys)
        model = os.getenv("CHARM_HERMES_MODEL", "")
        if model:
            kwargs["model"] = model

        api_key = os.getenv("CHARM_HERMES_API_KEY", "") or os.getenv("OPENROUTER_API_KEY", "")
        if api_key:
            kwargs["api_key"] = api_key

        base_url = os.getenv("CHARM_HERMES_BASE_URL", "")
        if base_url:
            kwargs["base_url"] = base_url

        # Merge any explicit config the user set in their entry point
        if provider_config:
            kwargs.update(provider_config)

        return kwargs

    # ------------------------------------------------------------------
    # Core execution: invoke
    # ------------------------------------------------------------------

    def _prepare_inputs(self, inputs: dict[str, Any]) -> str:
        """Extract the message and handle dynamic UI hints/model overrides."""
        # 1. Dynamic Model Override
        if os.getenv("CHARM_METER_JOB") == "1":
            if "model" in inputs and inputs["model"] != os.environ.get("CHARM_HERMES_MODEL"):
                return ""
        elif "model" in inputs and isinstance(inputs["model"], str):
            model_val = inputs["model"]
            # Set env so _build_agent_kwargs picks it up during instantiation
            os.environ["CHARM_HERMES_MODEL"] = model_val
            # If already instantiated, update the instance directly
            if hasattr(self.agent, "model"):
                self.agent.model = model_val

        # 2. Extract primary message
        user_input = str(inputs.get("query", inputs.get("input", "")))

        # 3. Flatten extra UI fields into the prompt (like OpenClaw)
        for k, v in inputs.items():
            if k not in [
                "query",
                "input",
                "model",
                "__charm_thread_id__",
                "__charm_state__",
                "history",
                "messages",
            ]:
                user_input += f"\n\n[{k}]: {v}"

        return user_input.strip()

    def _parse_output(self, raw_output: Any) -> Any:
        """Parse potential UI render JSON from raw output."""
        import json
        if isinstance(raw_output, str) and "_charm_render_type" in raw_output:
            try:
                parsed = json.loads(raw_output)
                if isinstance(parsed, dict) and "_charm_render_type" in parsed:
                    return parsed
            except json.JSONDecodeError:
                pass
        return raw_output

    def _turn_output(self, result: Any) -> Any:
        # Hermes may include a human-readable final_response even on HTTP failure.
        if isinstance(result, dict):
            if (result.get("failed") or result.get("interrupted")
                    or result.get("completed") is False or result.get("error")
                    or result.get("status") in ("failed", "error", "cancelled")):
                raise RuntimeError("Incomplete Hermes turn")
            result = result.get("final_response") or result.get("response") or result.get("output")
        if result is None or (isinstance(result, str) and not result.strip()):
            raise RuntimeError("Missing Hermes reply")
        return self._parse_output(result if isinstance(result, str) else str(result))

    @staticmethod
    def _turn_error(error: Exception) -> dict[str, str]:
        # Never forward raw provider errors, request bodies or credentials.
        logger.warning("Hermes turn failed (%s)", type(error).__name__)
        return {
            "status": "error",
            "error_type": type(error).__name__,
            "message": "Hermes could not complete this reply. Check the model connection and retry.",
        }

    def invoke(
        self, inputs: dict[str, Any], callbacks: list[Any] | None = None
    ) -> dict[str, Any]:
        """Execute a single Hermes conversation turn.

        Parameters
        ----------
        inputs : dict
            Must contain ``query`` (the user message).  May also contain
            ``session_id`` for cross-turn continuity within a daemon.
        callbacks : list, optional
            Charm callback handlers (currently unused; streaming is bridged
            via Hermes's own callback system).

        Returns
        -------
        dict
            ``{"status": "success", "output": "<assistant response>"}``
            or ``{"status": "error", ...}`` on failure.
        """
        user_message = self._prepare_inputs(inputs)

        if not user_message:
            return {
                "status": "error",
                "error_type": "InputError",
                "message": "No 'query' or 'input' field provided in inputs.",
            }

        logger.info("Hermes invoke — message length: %d chars", len(user_message))

        try:
            agent = self._ensure_agent()
            # Hermes AIAgent.run_conversation returns a dict with full
            # metadata: {"response": str, "messages": [...], "usage": {...}}
            result = agent.run_conversation(user_message=user_message)

            # Extract the final assistant text
            return {"status": "success", "output": self._turn_output(result)}
        except Exception as e:  # noqa: BLE001 - redact arbitrary provider and plugin exceptions
            return self._turn_error(e)

    # ------------------------------------------------------------------
    # Streaming execution
    # ------------------------------------------------------------------

    def stream(
        self, inputs: dict[str, Any], callbacks: list[Any] | None = None
    ) -> Generator[Any, None, None]:
        """Stream a Hermes conversation with real-time token output."""
        import queue
        import threading
        
        user_message = self._prepare_inputs(inputs)

        if not user_message:
            yield {
                "status": "error",
                "error_type": "InputError",
                "message": "No 'query' or 'input' field provided in inputs.",
            }
            return

        try:
            agent = self._ensure_agent()
        except Exception as e:  # noqa: BLE001 - redact arbitrary provider and plugin exceptions
            yield self._turn_error(e)
            return

        q = queue.Queue()

        def _on_stream_delta(delta: str) -> None:
            q.put({"type": "token", "content": delta})

        def _on_tool_start(tool_name: str, tool_input: Any) -> None:
            q.put({"type": "tool_start", "tool": tool_name})
            try:
                # pyrefly: ignore [missing-import]
                from charm.core.io import CharmEmitter
                CharmEmitter.emit_tool_usage(tool_name, 1)
            except ImportError:
                pass

        def _on_tool_complete(tool_name: str, result: Any) -> None:
            q.put({"type": "tool_complete", "tool": tool_name})

        if hasattr(agent, "stream_delta_callback"):
            agent.stream_delta_callback = _on_stream_delta
        if hasattr(agent, "tool_start_callback"):
            agent.tool_start_callback = _on_tool_start
        if hasattr(agent, "tool_complete_callback"):
            agent.tool_complete_callback = _on_tool_complete

        def worker():
            try:
                result = agent.run_conversation(user_message=user_message)
                output = self._turn_output(result)
                q.put({"type": "success", "content": output})
            except Exception as e:  # noqa: BLE001 - redact arbitrary provider and plugin exceptions
                q.put({"type": "error", "error": e})
            finally:
                q.put(None)

        t = threading.Thread(target=worker)
        t.start()

        while True:
            item = q.get()
            if item is None:
                break
            
            if item["type"] == "token":
                yield {"status": "streaming", "delta": item["content"]}
            elif item["type"] == "tool_start":
                yield {"status": "streaming", "delta": ""} # Tool start heartbeat
            elif item["type"] == "tool_complete":
                yield {"status": "streaming", "delta": ""} # Tool end heartbeat
            elif item["type"] == "success":
                yield {"status": "success", "output": item["content"]}
            elif item["type"] == "error":
                yield self._turn_error(item["error"])

        t.join()

    # ------------------------------------------------------------------
    # State & tools (BaseAdapter contract)
    # ------------------------------------------------------------------

    def get_state(self) -> dict[str, Any]:
        """Return current agent state (session info, memory stats)."""
        state: dict[str, Any] = {}
        agent = self.agent if hasattr(self.agent, "run_conversation") else None
        if agent:
            state["session_id"] = getattr(agent, "session_id", None)
            state["model"] = getattr(agent, "model", None)
            if self._hermes_home:
                state["hermes_home"] = self._hermes_home
        return state

    def set_tools(self, tools: list[Any]) -> None:
        """Hermes manages its own toolsets; this is a no-op."""
