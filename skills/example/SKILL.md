---
name: example
description: Example skill demonstrating the skill system
---

# Example Skill

This is an example skill. Skills provide specialized instructions that the agent loads on demand via the `load_skill` tool.

## Usage

Call `load_skill` with the skill name to load its content into context.

## Behavior

- Skills are loaded from `SKILL.md` files in subdirectories
- Each skill has a name, description, and body defined in frontmatter
- The agent can reference skills when handling specialized tasks
