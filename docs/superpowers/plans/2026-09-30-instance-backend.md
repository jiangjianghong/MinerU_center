# Instance BACKEND support

## Confirmed design

The add/edit instance dialogs offer `pipeline`, `vllm-async-engine`,
`vllm-engine`, and a custom option. Custom means a user-entered string,
as confirmed by the user. Trim outer whitespace and reject empty values.
Editing an existing custom backend must show its saved value. Keep the
default backend as `pipeline`.

The API and instance pool currently enforce an enum. Use a shared validated
string type for request models and instances; retain named preset constants.
SQLite already stores text and needs no migration. Preserve existing task
backend precedence: explicit task values win; auto/missing uses the instance.

## Implementation and verification

- [x] Add API regression coverage in `tests/test_instance_backends.py` for
  preset/custom creation, edits, SQLite reload, whitespace validation,
  default behavior, and MinerU request forwarding. Run it and confirm the
  new values fail under the existing enum restriction.
- [x] Update `app/models/instance.py`, `app/services/instance_pool.py`, and
  `app/api/instances.py` to accept validated backend strings without enum
  conversion or `.value` access. Rerun API coverage.
- [x] Extend both forms in `ui/src/components/InstancePanel.vue` with shared
  options and separate custom text fields; resolve the actual string before
  validation/submission. Add matching Chinese/English messages in i18n.
- [x] Verify actual add/edit form handlers with Node's built-in test runner;
  verify Vue templates with the production build. No new frontend dependencies.
- [x] Run `uv run --with pytest --with pytest-asyncio pytest tests -q`, frontend behavior
  tests, `npm run build` in `ui`, and `git diff --check`; review final diff.

## Results

- Backend regression: 5 failures before implementation, all 10 pass after.
- Frontend form regression: 4 failures before implementation, all 4 pass after.
- Full backend suite: 27 passed (3 existing Pydantic deprecation warnings).
- Vite production build: passed (bundle size warning).
- Whitespace check: passed.
