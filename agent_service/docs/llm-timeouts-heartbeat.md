# LLM inactivity timeouts and Redis activity leases

## Defaults (seconds)

- `LLM_REQUEST_TIMEOUT_SECONDS=600`: maximum wait for the **first streaming chunk** or **between subsequent chunks**. An active stream has no total-duration cap. Non-streaming requests have a 600-second total deadline. OpenAI and Anthropic wrappers share this policy, including `ainvoke` on `streaming=True` models. Subagents, their final synthesis and auxiliary/supervisor models built through the common factory inherit it. Reasoning and tool-call deltas count as chunks; transport-only SSE comments/pings are not model chunks. SDK timeouts are also explicit; SDK retries are disabled. The main retry/stream-to-invoke/lite-fallback helpers do not retry timeout errors. Other existing application retries remain unchanged.
- `AGENT_RUN_TTL=900`, `AGENT_LOOP_TTL=900`: 15-minute activity leases, **not** maximum run duration. Both gateway containers and task-trigger locks use the same configuration. Existing deployment overrides win; change any old `3600` / `86400` values explicitly.

## Renewal

Main gateway renews leases on existing `/internal/bot_stream` and `/internal/bot_status` agent POSTs, before handling flow/text/diff. Sigma still carries content via Redis pub/sub; activity from that same publishing path sends a lease-only POST to Sigma (at most once per 30 seconds/request). This adds no displayed statuses or subagent status protocol.

Renewal is atomic Lua: the running key must already exist and belong to that request ID. Its TTL and an existing loop flag are extended; matching reasoning state is kept alive as well. A stopped/expired run is not recreated, an old request cannot renew a newer run, and the original `started_at` is never rewritten. UI elapsed duration uses `started_at`, not time since the latest renewal. Browser polling does not renew leases.

This is **activity-driven**, not a background timer that would keep a hung task alive. No activity for 15 minutes means the flags expire. In particular a long silent external tool, or a chain of subagent calls without existing gateway signals, can outlive the displayed lease. No new per-subagent progress feed is included. Self-loop tick admission/durable recovery and re-establishing an expired lease are outside this patch; an existing loop flag is renewed only together with its owned running key.

## Timeout outcome

A main-model timeout produces an explicit timeout message and `success=false`, using the existing final-delivery path. A subagent timeout becomes its existing error tool result, allowing the parent to continue. Auxiliary timeout follows its existing caller error handling. Already performed tools are not rolled back; this is not a deadline for the entire multi-step run or a tool execution timeout.

An expired request or inactivity timeout cancels the HTTP operation. Normal cooperative SDK cancellation is required; Python cannot forcibly terminate a coroutine that suppresses cancellation. Stream cleanup has a separate 1-second grace to avoid hanging indefinitely on close. Sync SDK calls have explicit socket timeout/no SDK retries; application agent paths use async methods and receive the non-stream total / stream inactivity timeout. Each chunk wait gets a fresh budget; time spent by the consumer processing a yielded chunk does not spend that budget.

## Deploy

Separate branch based on `merge/stopquota-personal-keys` (`e9d2e1d`). No DB migration. Rebuild/restart `agent_service`, `gateway`, `gateway_sigma`, and `chats-consumer` (task-trigger lease default). Docker Compose passes all three settings. Existing Redis leases are not bulk rewritten; new starts and subsequent valid activity use the new values. This patch does not recover tasks interrupted by a process restart.

## Verification

- Local HTTP servers, no provider calls: OpenAI/Anthropic no headers, stalled stream, active streams lasting beyond the timeout (direct stream and streaming invoke), stalled streams after earlier activity, successful invoke and successful stream; tool-bound model calls use the same deadline. One request only after timeout, sockets close.
- Main error final and retry/fallback bypass, real subagent tool timeout result, Sigma activity debounce.
- Real Redis 7: lease survives its original expiry after refresh, expires without activity, wrong owner rejected, no resurrection, start timestamp unchanged, reasoning TTL refreshed.
- Gateway route functions tested directly from production source, with external transport mocked. This is not a full production end-to-end deployment test.

### Results in the isolated workspace

After the inactivity-policy amend: 276 selected agent tests, 28 gateway tests and 38 task-consumer tests passed (342 total). Local HTTP tests use a 0.35-second timeout: both providers successfully stream for over 0.7 seconds, directly and through streaming `ainvoke`; first-chunk hangs and stalls after earlier activity expire and close the connection without retry. A broader attempted collection including `test_llm_key_gate_main.py` was blocked by the test environment missing `uvicorn`; that module and `test_stop_message.py` were not part of this revalidation. The original implementation had 219 targeted agent / 30 gateway / 38 task-consumer passes. Additional model/process regressions: 69 passed, 1 xfailed, 13 failed; **exactly the same 13 tests fail on the untouched e9d2e1d baseline** in the same environment (stale output-contract/model expectations). No new failure in that comparison. Full dependency install / production containers were not exercised. Test dependency versions follow the currently permitted LangChain range; deployed versions must be checked on rollout.
