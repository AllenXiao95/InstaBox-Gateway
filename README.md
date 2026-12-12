<p align="center">
  <img src="instabox_gateway/web/logo.svg" width="112" height="112" alt="InstaBox Gateway logo">
</p>
<h1 align="center">InstaBox Gateway</h1>
<p align="center">Multiple accounts. One local endpoint.</p>
<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

Manage multiple [InstaBox](https://instabox.sh) accounts from one local console. Inspect GPU machines, run commands by name, transfer files, and monitor jobs. The Gateway keeps upstream API keys in an encrypted local store. Scripts and tools such as Codex can use a separate execution credential.

![InstaBox Gateway machine inventory with hardware and account filters](assets/console.webp)

## Quick start

### 1. Install and open the console

Use Python 3.9 or newer. Python 3.11–3.13 is recommended.

```sh
git clone --branch feat/instabox-upstream-console https://github.com/AllenXiao95/InstaBox-Gateway.git
cd InstaBox-Gateway
python -m venv .venv
```

Activate the environment with `source .venv/bin/activate` on macOS/Linux or `.\.venv\Scripts\Activate.ps1` in Windows PowerShell.

```sh
python -m pip install .
igw up
```

On first use, choose and confirm a passphrase of at least 12 characters. **`igw up`** starts the service in the background and opens a signed-in browser window without printing tokens. Run it again to reopen the same service. After a stop, enter the passphrase once to unlock it. Use `igw up --no-open` to skip the browser.

### 2. Add an account and choose a machine

In **Accounts → Add account**, enter an alias and an InstaBox API key. Use **Settings** to protect any machines that clients must leave alone. The sign-in form accepts only a local admin token.

On **Machines**, press `/` to search by name, ID, alias or GPU model. Filter by account, hardware, state or protection. Click **Run** on a running machine to open **Commands** with that target selected. Type `pwd` and press **Ctrl+Enter** or **⌘+Enter** to submit. Changing filters keeps your selection. If you have no machines, see [Create and manage machines](#create-and-manage-machines).

### 3. Run a command from the terminal

Pair the CLI once while the Gateway is unlocked. List machines to find their names and IDs.

```sh
igw-client login
igw-client machines --specs
```

Replace `lab` with your account alias and `build` with the name of a running machine.

```sh
igw-client run lab/build -- pwd
igw-client run --json --timeout 180 lab/build -- python3 --version
```

`run` accepts an exact machine name or ID. Add the account alias or ID before `/` to narrow the search. Ambiguous matches, incomplete or cached inventories in scope, protected machines and machines that are not running all block execution. Each invocation resolves the name again and leaves the saved workspace unchanged. Use a [binding](#fixed-targets-and-file-transfers) for a sequence of commands that must stay on one machine.

By default, `run` writes remote stdout and stderr to their respective streams and returns the remote exit code. Put `--json`, `--cwd` and `--timeout` **before** the target. The default timeout is 60 seconds. The console and `run` support 1–600 seconds. Existing synchronous `exec` and `schedule-exec` retain their 120-second limit.

## Create and manage machines

| Goal | In the console |
| --- | --- |
| Create a machine | Open **Machines → Create machine**. Choose an account and template. For a GPU template, check model and count. The account and template determine available sizes. |
| Change settings | Click a machine name or **•••**, then **Configure**. Fill in only the changes you want. Options include CPU and RAM, system and data disks, idle pause, run limit and outbound network rules where supported. |
| Manage state | In machine details, start a stopped machine, stop a running one or suspend it if supported. Resuming a paused machine requires owner policy and explicit approval. |
| Wait for capacity | When creating or starting a GPU or macOS machine, enter a wait time in minutes to request queuing. Open **Queue & snapshots → GPU queue** to inspect GPU entries. Use **Leave queue** in machine details to cancel a pending entry. |
| Copy a machine | Use **Save snapshot**, then **Queue & snapshots → Snapshots → Create from snapshot** when ready. GPU snapshots require a stopped machine and both disks. **Fork machine** is available for eligible non-GPU machines. |

**Check the account, machine ID and proposed changes before confirming.** Creating or starting machines can incur charges. Stopping ends running processes, resizing can cause a restart and these disk controls only allow growth. Restricted outbound mode with both allowlists empty blocks all outbound traffic. Cancelling a queued creation can discard an unstarted machine. Snapshots and forks can retain sensitive files.

### GPU inventory and scheduling

Replace `ACCOUNT_ID` with the local account ID from `machines`. Use `specs` to inspect allowed sizes and idle settings. Use `machines --specs` for actual machine configurations. The example below probes machines with at least two L4 GPUs, then runs `nvidia-smi -L` on one idle match.

```sh
igw-client --account ACCOUNT_ID specs
igw-client --account ACCOUNT_ID resources --gpu l4:2
igw-client --account ACCOUNT_ID schedule-exec --gpu l4:2 -- nvidia-smi -L
```

The optional `--gpu MODEL[:COUNT]` filter works with `resources`, `schedule` and `schedule-exec`. Use the exact lowercase model from `spec.gpuType`. The minimum count defaults to one and must be a power of two. The scheduler runs a probe on existing machines and only selects a GPU match when the probe reports no active GPU compute process. It never provisions hardware or joins the provider queue. See [scheduler details](#experimental-idle-aware-cross-account-scheduler).

### HTTP access

Send `Authorization: Bearer <execution-token>` to the loopback Gateway for `/api/v1/`. The `/api/admin/` routes require an admin credential or a signed-in owner session. The owner console handles confirmation and session CSRF headers.

| Method and local route | Purpose |
| --- | --- |
| `GET /api/v1/machines?specs=1` | Add hardware and runtime details when available. Omit `specs` for the original response. Optional `accountId` limits the list. |
| `GET /api/v1/specs?accountId=ACCOUNT_ID` | Read account configuration choices. |
| `POST /api/v1/commands` | Run a synchronous command with `target`, either `argv` or `cmd`, and optional `timeoutSeconds` up to 600. |
| `GET /api/admin/compute/{action}` | Use `templates`, `queue`, `snapshots`, `snapshot` or `operation`. Supply `accountId` and, for an individual record, `snapshotId` or `operationId`. |
| `POST /api/admin/compute/{action}` | Use `create`, `configure`, `start`, `suspend`, `stop`, `cancel`, `snapshot` or `fork`. |

For writes under `/api/admin/compute/`, send JSON with `accountId`, `confirm: true`, and action-specific `options`. Include `machineId` for every action except `create`. Include a unique `Idempotency-Key` of 8–128 letters, digits, underscores or hyphens. Keep the same key for the same request. **HTTP 202 means accepted.** Check the returned `op_…` ID with `operation` or **Check original operation**. If the outcome is unknown, check **Commands → History** and the target before taking further action.

## Usage & billing

Pick an account in **Usage & billing** to see the workspace’s month-to-date usage, remaining monthly allowance, credit balance and room under its spend cap. These balances have different purposes. Accounts can share a workspace, so the console keeps them separate. **View details** shows compute, disk and egress at list price per machine. The screenshot uses synthetic data.

![Example workspace billing breakdown](assets/billing.webp)

- **Rated amounts** follow the UTC calendar month and can lag by an hour. Check the rating timestamp. Missing amounts appear as a dash. Admin credentials or an owner session can read `GET /api/admin/usage?accountId=ACCOUNT_ID` and `GET /api/admin/usage/machines?accountId=ACCOUNT_ID`. The latter accepts `from`, `to` (RFC 3339 with time zone), `limit` and `offset`. Execution credentials cannot read either endpoint.
- **Runtime estimates** use [public prices](https://instabox.sh/docs/account/pricing) checked on 2026-12-12. GPU estimates include CPU and RAM. Mac estimates use template lease prices when available. Two L4s at their default size cost about $1.53 per running hour. The max-run setting gives a duration for the estimate. It does not set a spending limit. List prices and estimates are before allowances and credits.
- **After shutdown**, excess allocated data disk and unexpired Mac lease minimums can still incur charges. For top-ups, plan changes and spending limits, verify your workspace on the [official billing page](https://dashboard.instabox.sh/billing). Gateway reads [official usage](https://instabox.sh/docs/account/billing) and cannot change billing or initiate payments.

## Local access and compatibility

The two-step setup remains available with `igw init` followed by `igw serve --open`. **`igw init` displays both local tokens.** Keep them private. Use `igw open` to open an already running service or `igw token admin` for manual sign-in. Startup ignores `.env` files.

Browser sign-in uses a single-use ticket valid for 60 seconds. Sessions last up to eight hours and end on sign-out or service restart. Switch between **English** and **简体中文** in the header. Synchronous output stays in page memory, while background task logs stay on the target. Keep secrets out of commands, as the upstream service may record them.

Pairing saves the execution credential and local profile in an owner-only file in the application data directory. Use the same `--data-dir` as the service. For a custom port, pair with `igw-client --url http://127.0.0.1:18762 login`. `IGW_URL` overrides the paired URL, which defaults to `http://127.0.0.1:18761` before pairing. `IGW_TOKEN` overrides the paired token. Without either credential, the client prompts. `igw-client logout` removes the profile and leaves the shared token valid.

## Fixed targets and file transfers

```sh
igw-client machines
igw-client select
```

`select` chooses an eligible running machine by priority and returns `binding.id`. Reuse that value in place of `BINDING_ID`. The upload example assumes a local `hello.txt`.

```sh
igw-client --binding BINDING_ID exec -- printf hello
igw-client --binding BINDING_ID upload ./hello.txt /data/home/igw-workspaces/demo/hello.txt
igw-client --binding BINDING_ID download ./received.txt /data/home/igw-workspaces/demo/hello.txt
```

For an explicit target, use `igw-client --account ACCOUNT_ID --machine MACHINE_ID select`. Replace the uppercase placeholders with returned IDs. Commands return the remote exit code. Downloads refuse to overwrite an existing local file.

Downloads stream with bounded memory and support large files. Use `--sha256` to check a trusted SHA256 digest and `connection-info` to refresh SSH metadata.

```sh
igw-client --binding BINDING_ID download ./package.tar.gz /data/home/igw-workspaces/package.tar.gz --sha256 EXPECTED_SHA256
igw-client --binding BINDING_ID connection-info
```

The first binding discovers and caches SSH metadata (host, port, username and host CA). Discovery does not issue login credentials, connect over SSH, or prove SSH reachability. Missing SSH permissions do not block binding or independent HTTP capabilities.

Downloads write to a uniquely named `.part` file beside the destination and publish it only after receiving all declared bytes and passing any supplied checksum. Interrupted or checksum-failed files are retained. Automatic resume and HTTP Range are not supported. `--timeout` sets socket inactivity timeout (default 75 seconds). Total transfer time is limited to two hours. Without `--sha256`, the client computes a checksum without independently verifying it.

The corresponding HTTP routes are `POST /api/v1/bindings`, `POST /api/v1/exec`, `GET/PUT /api/v1/file` and `GET /api/v1/connection-info`. File and connection requests accept either a binding or an explicit account and machine.

## Experimental idle-aware cross-account scheduler

Use the scheduler for short jobs that can run on any eligible machine. Limit the search to one account by placing `--account ACCOUNT_ID` before the command.

```sh
igw-client resources
igw-client schedule-exec --timeout 30 -- python3 -c 'print(123)'
```

The scheduler probes up to eight running, unprotected machines at once using a read-only Python command on each target. It samples `/proc/stat`, `/proc/meminfo`, load per CPU and, when available, NVIDIA compute PIDs via `nvidia-smi`. Idle requires CPU ≤ 35%, available memory ≥ 15%, load per CPU ≤ 0.75 and no detected GPU compute process. If GPU status is unavailable, a request with `--gpu` excludes the machine. Without a GPU filter, CPU and memory checks can still qualify it.

Selection excludes active Gateway tasks and unexpired scheduler leases. It prefers lower account priority numbers, then lower CPU usage, then stable IDs. To manage a lease yourself, use the following commands, replacing `LEASE_ID` with the returned `lease.id`. Use `binding.id` for execution or file transfer between allocation and release.

```sh
igw-client schedule --lease-seconds 900
igw-client lease-renew LEASE_ID --lease-seconds 900
igw-client lease-release LEASE_ID
```

Under `/api/v1/scheduler/`, `GET resources` accepts `accountId` and `gpu`. `POST allocate` and `POST exec` accept `accountIds` and `gpu`, for example `{"gpu":"l4:2","argv":["nvidia-smi","-L"]}` for execution. `POST renew` takes `leaseId` and `leaseSeconds` (30–3600). `POST release` takes `leaseId`. Expired or released scheduler leases invalidate their bindings. Ordinary bindings, SSH and external jobs do not honor these local reservations.

`schedule-exec` validates the command before probing, creates its own lease and releases it after confirmed completion. Timeouts and ambiguous failures leave the lease uncertain. For an error after allocation, look for `leaseId`, `bindingId` and `leaseReleased` in `error.scheduling` or CLI stderr. If the entire response is lost, these fields cannot recover the lease. Verify the remote state before retrying. Releasing a lease does not stop remote processes.

## Workspaces and background tasks

Save one workspace after choosing a binding. Replace IDs and paths with your own. Commands below assume your project contains the referenced scripts.

```sh
igw-client --binding BINDING_ID workspace add --name demo --remote-root /data/home/igw-workspaces/demo --local-root "$PWD"
igw-client workspace list
igw-client use WORKSPACE_ID
igw-client exec -- pwd
igw-client test -- python3 -m unittest
igw-client git -- status --porcelain=v1
igw-client upload ./hello.txt hello.txt
```

The profile supplies the fixed workspace. Its remote file paths are relative to `remoteRoot`. Local upload/download paths must stay inside `localRoot`. Execution checks the actual cwd and repository root. Git queries support `status --porcelain=v1`, `diff --stat`, and `rev-parse HEAD`. The raw binding APIs remain available for compatibility and do not inherit workspace guards.

```sh
igw-client task start --submission-id demo-build-001 --argv '["python3","build.py"]' --preflight-argv '["python3","preflight.py"]' --verify-argv '["python3","verify.py"]' --resume-argv '["python3","build.py","--resume"]'
igw-client task status TASK_ID
igw-client task logs TASK_ID --channel stdout --offset 0
igw-client task cancel TASK_ID
igw-client task resume TASK_ID --submission-id demo-resume-001
igw-client task verify TASK_ID --submission-id demo-verify-001
```

You can also start a background command from `exec`.

```sh
igw-client exec --mode background_task --submission-id demo-build-002 -- python3 build.py
```

Submit returns after preflight and a short launch-confirmation window, with a task ID and dispatch state. On a lost response, reuse the **same submission ID** or query the original task. Never invent a new ID to retry an unknown write. `resume` requires a checkpoint-aware command declared at submission. It creates a linked attempt on the same workspace and machine. Without a verification command, exit zero confirms command success only.

Use `task watch` to monitor an existing Builder without starting it again.

```sh
igw-client task watch --submission-id existing-build-001 --status-path work/state/run.json --stdout-path work/logs/build.log
igw-client task events
```

Watched tasks are read-only. Verification is labeled as producer-reported. Use the original Builder controls for them. Logs are paged (64 KiB). The response offset continues the next read. The Gateway monitors tasks without a running Codex turn. Remote workers continue after the Gateway stops monitoring. Reopen and unlock it to reconcile. No automatic machine wake, job replay, or resource cleanup occurs.

Ordinary background tasks should run their work in the foreground under the runner. If a Builder's `start` command detaches another process, monitor its state with `task watch`. A successful launch command does not establish that the build finished.

Completion, failure and blocking events appear in **Tasks**. On macOS, system permissions and Focus settings determine whether notifications appear. Linux uses `notify-send` if available. Windows desktop notifications are currently unavailable. Unsupported or denied desktop delivery is recorded in the task event, with the task result retained. No notification requires an open browser or automatically starts a Codex turn.

## Files and Google Drive

Open **Files** in the console. Browse local directories on the left. Select a running InstaBox machine on the right to browse `/data`. No workspace registration is needed, and browsing is independent of the execution `fileRoot`. Both panes have their own path navigation and pagination. Click **Download to local** to save a remote file into the directory shown on the left when the download is accepted.

Downloads run in the local Gateway background. Closing the page or switching machines does not redirect or cancel an accepted download. The transfer list shows byte progress, results, and the SHA256 of the received bytes. Transfers use bounded buffers without a Gateway file-size cap. Existing files are never overwritten, and incomplete temporary files are not published. Stopping Gateway interrupts transfers. HTTP Range/automatic resume and folder archives are not included. Remote symlinks are not followed, browsing never actively resumes a machine, and machine protection rules still apply.

Local browsing, remote `/data` browsing, and downloads to local disk use `/api/admin/files/` and require an owner management session or admin token. Execution clients retain their existing `fileRoot` and fixed-workspace boundaries.

Private Google Drive access uses OAuth on Google's website. Once the app identity is configured, click **Sign in to Google** to open authorization. The console automatically detects success, denial, or expiration without a manual refresh. If a new tab is blocked, use **Continue Google authorization**. Advanced setup is secondary and does not need to be repeated for normal sign-ins.

The maintainer configures the app identity once. This checkout contains no real OAuth app credentials. An unconfigured installation shows **Set up Google sign-in → Maintainer setup (advanced)**.

1. Create or select a Google Cloud project and enable the [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com).
2. In **Google Auth Platform**, configure **Branding**, **Audience**, and **Data Access**. Personal Google accounts use an External audience. Add your account under Test users during testing. Recursive reads use `https://www.googleapis.com/auth/drive.readonly`. Upload-folder approval separately requests `https://www.googleapis.com/auth/drive.file` and requires the **Google Picker API** enabled in the same project.
3. Create a **Desktop app** OAuth client under [Clients](https://console.cloud.google.com/auth/clients) and download its JSON. Do not select Web application. Keep client credentials and Google tokens outside Git.
4. Import the JSON once in the console's advanced maintainer setup. The configuration and tokens are encrypted in the existing local store. This setup does not replace Google's consent step.
5. Click **Sign in to Google**, select your account, and grant read access on Google. The console then browses My Drive or Shared with me. Explicitly approve read selections. Upload-folder approval opens Google Picker and requires the same account and exact destination folder.

Maintainers can also provision the application identity at the first startup instead of importing JSON through the web UI. On macOS/Linux, use your own absolute path outside the repository.

```bash
chmod 600 /absolute/private/google-drive-client.json
IGW_GOOGLE_OAUTH_CLIENT_FILE=/absolute/private/google-drive-client.json igw serve --open
```

Preserve any existing `IGW_UPSTREAM_PROXY`, `SSL_CERT_FILE`, or other required startup settings. The file must be outside Git repositories with owner-only POSIX permissions. Restrict its ACL on Windows. Import occurs only when no encrypted OAuth configuration already exists. Existing client configuration and connections are never replaced by this environment setting. After successful import, subsequent launches use encrypted storage without the variable. Invalid provisioning blocks Drive sign-in while other Gateway features remain available.

One maintainer-registered app can serve its permitted users without each user creating a Google Cloud project. Each local installation still needs the maintainer-provided app configuration. Public distribution and restricted scopes are subject to [Google OAuth policies](https://developers.google.com/identity/protocols/oauth2/policies) and [Drive scope requirements](https://developers.google.com/workspace/drive/api/guides/api-specific-auth). Testing mode or organizational policy may limit which accounts can sign in.

Online reads, file downloads, background recursive snapshots to a fixed workspace, and new-file uploads to approved folders are supported. Trusted execution clients see only approved selections and never receive Google tokens. Overwrite, delete, and move operations are not exposed.

`drive.readonly` permits reading the entire Drive at the Google authorization layer. Selection restrictions are enforced by this application. `drive.file` also permits modifications to app-authorized files, but this application exposes only new-file uploads. Google still enforces folder permissions. A denial does not trigger broader authorization. Disconnecting removes local tokens. Revoke the Google account grant separately in Google’s security settings. Online reads connect from the local Gateway directly to Google. Only snapshots are then sent to the remote workspace.

There is **no Gateway-imposed file-size cap**. Reads and Gateway uploads stream with bounded buffers. Google uploads use resumable chunks. Native Google export limits, provider quotas, available disk space and inactivity timeouts still apply. Text previews display up to 256 KiB. The full file remains downloadable. Docs export as TXT, Sheets as XLSX, and Slides as PDF. Online reads do not persist disk copies and are not a filesystem mount or document editor. Shortcuts are not followed. Shared-with-me items remain subject to owner download permissions. Shared Drives have not received separate live acceptance.

Snapshots run in the local Gateway’s background worker and write a manifest under `inputs/google-drive/<task-id>/` on the fixed remote workspace. Closing the page does not cancel a snapshot. Stopping the local service interrupts its transfers. Resume explicitly after restarting. Completed remote files are checked by SHA256 before reuse. Unknown upload outcomes retain the original Drive file ID and an encrypted resumable session. Re-submit the same file with the same Idempotency-Key to query the accepted offset and send only missing Google chunks, or reconcile an already completed upload. The browser retains the key for the same selected file while the page is open. Scripts should retain their own stable key. If the session was lost before its URL was recorded, reconcile rather than blindly creating another file. Upload validation and snapshots use private temporary local staging, so sufficient local disk space is required.

HTTP clients use the existing local authentication. Owner-only routes configure OAuth, browse all accessible Drive metadata and approve selections. Execution clients can use the following routes.

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/api/v1/persistent-files?bindingId=…&path=.` | Browse the configured persistent root |
| GET | `/api/v1/workspaces/{id}/files?path=.` | Browse a registered workspace |
| GET | `/api/v1/persistent-file?bindingId=…&path=…&download=1` | Stream a persistent file |
| GET | `/api/v1/file?workspaceId=…&path=…&download=1` | Stream a workspace file |
| GET | `/api/v1/drive/selections` | List approved Drive selections |
| GET | `/api/v1/drive/selections/{id}/files` | List a selected folder (`parentId` / `pageToken` optional) |
| GET | `/api/v1/drive/selections/{id}/content?fileId=…` | Read/download selected content |
| POST | `/api/v1/drive/imports` | Background snapshot with JSON `selectionId`, `workspaceId` |
| POST | `/api/v1/drive/selections/{id}/upload?name=…` | Add binary content to an approved folder |

Snapshot and upload requests require a stable `Idempotency-Key`. Query `/api/v1/drive/imports` for import/upload records. Import control uses `/api/v1/drive/imports/{id}/cancel` or `/resume`. Reconcile an upload using `/api/v1/drive/uploads/{id}/verify`. Native console downloads use the existing HttpOnly login session. Credentials never appear in download URLs.

The local Google integration tests use synthetic responses. Live Google OAuth, private Drive transfers and remote directory browsing still require verification.

## Operating notes

- Store application data outside Git. Default paths are macOS `~/Library/Application Support/InstaBoxGateway`, Linux `$XDG_DATA_HOME/instabox-gateway` (default `~/.local/share/instabox-gateway`), Windows `%LOCALAPPDATA%\InstaBoxGateway`. Override with `igw --data-dir PATH ...`.
- Set the port on startup with `igw up --port 18762`. Only loopback access is supported.
- Use `igw status` and `igw stop` without another unlock on newly started services. Both verify the owner-only service identity. Legacy instances fall back to passphrase-based control. Stopping the Gateway does not stop upstream machines or processes. Use `igw serve --foreground` for terminal-managed operation. Background mode does not install an auto-start service.
- Targets are shared, with no exclusive lease. A binding never silently moves to another account or machine.
- Resume requires both owner policy and explicit client permission. Queries do not actively resume machines. Platform auto-wake races may still occur.
- A timeout does not guarantee background processes have stopped. Unknown writes are not automatically replayed.
- File uploads and downloads stream without a Gateway file-size cap. Paths must stay within the configured file root. This path rule is not a filesystem sandbox for shell commands or symlinks.
- Workspace guards prevent accidental misrouting. Arbitrary shell code, Docker and Codex's direct local tools still use their own OS permissions. Files are not automatically synchronized. `.igw/` inside the remote workspace contains runner state and logs. Application credentials and profiles stay outside the checkout. Keep secrets out of command arguments and task logs.
- Local tests use synthetic upstream responses. Live GPU provisioning and background jobs still require verification on InstaBox. Desktop notifications depend on the local OS and permissions.

## Repository

```text
instabox_gateway/       Python service, CLI, client, and web assets
tests/                  Automated regression tests
assets/                 Console preview
.github/workflows/     Package checks
pyproject.toml         Installation and package metadata
MANIFEST.in            Source-distribution boundaries
README.md              English introduction and usage
README.zh-CN.md        中文介绍与用法
```

Run the tracked test suite from the repository root with `python -m unittest discover -s tests -v`. Tests are excluded from the runtime package. Keep credentials, local reports and runtime data outside Git.

## License

[MIT](LICENSE). This independent community project has no affiliation with InstaBox.
