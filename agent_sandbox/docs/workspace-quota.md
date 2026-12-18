# Workspace quota and shared-disk guard

`agent_sandbox/ws_quota.py` provides best-effort admission checks and a disk
watcher for sandbox Python and shell runs (synchronous and background). Workspace
uploads also have an admission check, but no continuous quota watch. This is not
a filesystem quota, a reservation, or hard per-workspace/DinD isolation.

## What is measured

- Workspace usage is `du -sxB1` of the whole workspace plus attributed DinD usage.
  Hidden files, `.git`, `.home`, and shadow snapshots under `.ws_meta/shadow`
  count, even when omitted from editor/file listings. `du` measures allocated
  blocks and does not cross filesystem boundaries.
- DinD usage adds container writable-layer `SizeRw` and image `Size` recorded in
  `.ws_meta/docker_owned.json`. After a run whose command/code text contains
  `docker`, objects created in its time window (with one-second padding) are
  attributed to that workspace; vanished objects are dropped from the record.
  This is a heuristic: concurrent runs can misattribute objects, and shared image
  layers can be counted more than once. Volumes, build cache, container logs,
  older/unrecorded objects, and indirect Docker calls are not reliably covered.
- Free space is checked with `statvfs` on the workspace filesystem, or
  `/tmp/exec` for runs without a workspace. Such runs have no workspace-size
  check. The guard assumes workspace storage and DinD `/var/lib/docker` share
  the same underlying disk. If they are on separate filesystems (including
  tmpfs for workspace-less runs), the check does not protect the other disk.

## Configuration

Set these in the deployment `.env`; `env.example` and the `agent_sandbox`
Compose environment use the same defaults as Python. Despite the `_GB` suffix,
size settings are GiB (1 GiB = 1024³ bytes). Percentages use 0–100 units;
`WS_WARN_RATIO` uses 0–1. All durations are seconds.

| Variable | Default | Purpose |
| --- | --- | --- |
| `WS_QUOTA_GB` | `30` | Block new non-cleanup runs above this workspace usage. |
| `WS_WARN_RATIO` | `0.8` | Warn above this fraction of the workspace quota. |
| `DISK_WARN_FREE_GB` | `15` | Absolute free-space warning threshold. |
| `DISK_MIN_FREE_GB` | `5` | Absolute free-space admission threshold. |
| `DISK_KILL_FREE_GB` | `2` | Absolute free-space active-run stop threshold. |
| `DISK_WARN_FREE_PCT` | `10` | Percentage free-space warning threshold. |
| `DISK_MIN_FREE_PCT` | `3` | Percentage free-space admission threshold. |
| `DISK_KILL_FREE_PCT` | `1` | Percentage free-space active-run stop threshold. |
| `DISK_WATCH_INTERVAL` | `2` | Active-run disk polling interval. |
| `WS_USAGE_TTL` | `300` | Workspace usage cache lifetime. |
| `WS_DU_TIMEOUT` | `60` | Workspace `du` timeout. |
| `WS_DOCKER_TIMEOUT` | `5` | Default Docker API read timeout; container sizing uses 30 s. |

Each effective disk threshold is **the smaller** of its GiB value and its
percentage of total filesystem capacity, not the larger. Keep warning >
admission > stop thresholds, use a positive quota and durations, and a warning
ratio between 0 and 1. Invalid numeric settings are not consistently validated;
zero/negative values are not a supported disable switch.

## Admission, warnings, and active runs

- Before execution, free space below the admission threshold or cached workspace
  usage above quota rejects non-cleanup runs. Upload rejection returns HTTP 507.
- Below the warning free-space threshold or above the workspace warning ratio,
  execution is allowed with a `warning` in the run result.
- During execution, the watcher checks **free space**, not workspace usage. Below
  the stop threshold it sends SIGTERM then SIGKILL to processes carrying the
  inherited `AUGENT_RUN_TOKEN`, including detached descendants retaining that
  token. It also stops running DinD containers attributed to the workspace or
  created since the run started. Concurrent work can therefore be affected.
  Containers are stopped, not removed; images/volumes are not pruned, so an
  operator must still reclaim space. The run result reports the interruption.

Recognized cleanup/diagnostic shell commands bypass admission blocks, for example
`rm`, `du`, `df`, `git gc`, `git clean`, `docker rm`, `docker rmi`, and
`docker system prune`. Every component of a chain or pipeline must match the
allowlist. Recognition is syntactic: wrappers, substitutions, general output
redirection, and unsafe `find` actions can prevent exemption. Python code is
never classified as cleanup. **Cleanup still runs under the disk watcher** and
can be interrupted below the stop threshold. Use host/operator cleanup if needed;
inspect ownership before deleting or pruning shared DinD resources.

## Deployment and operational limits

From the repository root, edit the deployment `.env`, then validate without
printing rendered configuration or secrets:

```sh
docker compose --env-file .env -f docker-compose.yml config --quiet
```

For a nonsecret template check, replace `.env` with `env.example`. Do not publish
plain `config` or `config --environment` output. Deploy this feature with:

```sh
docker compose --env-file .env -f docker-compose.yml up -d --build --no-deps --force-recreate agent_sandbox
```

The service code is baked into the image. For later environment-only changes,
omit `--build` but recreate the container; `docker compose restart` alone does
not apply changed environment values. Settings are read at Python import time.
Plan for running jobs to be interrupted by recreation. No DinD restart is
required for these settings.

Usage is cached per server process. Expired/missing entries refresh in the
background: admission can use stale usage or no usage at all, so first runs and
rapid writes may exceed quota. A failed/timed-out `du` leaves total usage unknown;
Docker API failures can undercount, and free-space read failures skip protection.
Polling and stop latency allow overshoot. The guard is not an interception layer
for all writes: uploads after admission, editor/other API writes, detached work
after a run ends, and untracked DinD activity may grow storage without an active
watcher. Monitor the host and DinD disk independently, retain headroom, and use
filesystem quotas or separate storage where hard limits are required.
