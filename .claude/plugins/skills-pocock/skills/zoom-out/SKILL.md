---
name: zoom-out
description: Tell the agent to zoom out and give broader context or a higher-level perspective. Use when you're unfamiliar with a section of code or need to understand how it fits into the bigger picture.
disable-model-invocation: true
---

I don't know this area of code well. Go up a layer of abstraction. Give me a map of all the relevant modules and callers, using the project's domain glossary vocabulary.

Use the available tools in this order of preference:
- **graphify** connected → `graphify:query_graph` for an overview of what connects to what (hubs, god nodes in one query);
- **sentrux** connected → `sentrux:dsm` for the dependency matrix;
- **codegraph** connected → `codegraph_explore` with the area's name: the module hierarchy and cross-cutting call paths come back in one answer;
- `qex:search_code` for a semantic map of the topic (check the index age first);
- no MCP servers connected → `Glob` + `Read` of the module READMEs.

Present the map in the domain glossary of `CLAUDE.md` / `.claude/modes/_stack.md` — domain concepts, not file paths.
