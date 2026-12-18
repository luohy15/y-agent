# Architecture Invariants

Read this before moving code across packages, adding an entity, controller, CLI group or web leaf, or touching storage or ID conventions.

## Module ownership

- The host owns auth, sessions, dependencies, execution-node access and kernel tables; a module owns its domain tables, repository, service, API routes, CLI and UI. Modules live in the standalone `y-module` repository at a fixed canonical source path, independent of `Y_AGENT_HOME`. See [module-system.md](../prd/module-system.md).
- Module code does not import the host MCP connector runtime; host capabilities are exposed to modules through the module host contract.

## Layering

- Storage follows Entity (ORM) -> Repository (CRUD) -> Service (business logic) -> Controller (API). Controllers never call repositories directly.
- `chat` persists a JSON DTO plus promoted columns. The column is the write target and the only side SQL can reach, so every promoted field must be re-read when hydrating the entity; a field left out makes a manual column migration a silent no-op.
- All tool calls use OpenAI format internally; providers convert to native format.

## IDs

- Internal integer primary keys stay in DB foreign keys, ORM joins and internal queries.
- External surfaces (API payloads, URL path params, JWTs, S3 keys, cache keys, logs) use public string IDs (`chat_id`, `todo_id`, `user_id`, `activity_id`, `trace_id`, ...). Controllers must not expose integer IDs or integer FK fields.
- Entities without a public string ID are addressed by natural key (for example `name`), never by integer PK.
- A todo also carries a 6-hex `global_id`; owner routes and `--todo` accept either the per-user numeric `todo_id` or `global_id`, while stored references stay numeric.
