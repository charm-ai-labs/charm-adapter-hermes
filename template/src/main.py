"""
Hermes Agent Entry Point for Charm.

This module creates and exports a Hermes AIAgent instance configured for
headless execution inside the Charm Cloud Runner. The Charm adapter
(charm-adapter-hermes) picks up this factory via the ``entry_point``
declared in charm.yaml.

Customization:
  - Confirm OpenRouter access and price before the first run.
  - Set CHARM_HERMES_MODEL to choose another supported model.
  - Check that your provider supports the tools used by this agent.
  - Add ``enabled_toolsets`` / ``disabled_toolsets`` to control Hermes tools.
  - Declare variable names under runtime.adapter.environment_variables. Keep values in secrets.
"""

import os


def create_agent(**kwargs):
    # Import lazily so validation works without starting the model runtime.
    from run_agent import AIAgent
    # The Charm adapter redirects HERMES_HOME before this runs,
    # so all persistent data (sessions, skills, memory) will land on
    # the daemon's persistent workspace automatically.
    kwargs.setdefault("model", os.getenv("CHARM_HERMES_MODEL") or "openai/gpt-6.1-terra")
    kwargs.setdefault("quiet_mode", True)
    kwargs.setdefault("save_trajectories", False)
    return AIAgent(**kwargs)


agent = create_agent
