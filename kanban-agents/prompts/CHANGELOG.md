# Prompt changelog

Prompts are versioned with semantic versions in their frontmatter. Bump `version`
whenever you change a prompt's wording, and note why here, so a change in triage
behaviour can be traced to the prompt that caused it.

Each prompt file has `## System` and `## User` sections; `{{variable}}`
placeholders in the User section are filled by the agent. `allowed_backends`
must match the role table in `kanban_core/roles.py` (a test checks this).

## 1.0.0
- Initial gatekeeper, clinical_airgap, kanban_comms, research_memory and
  synthesize_rules prompts.
