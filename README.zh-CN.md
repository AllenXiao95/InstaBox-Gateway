<p align="center">
  <img src="instabox_gateway/web/logo.svg" width="112" height="112" alt="InstaBox Gateway 标志">
</p>
<h1 align="center">InstaBox Gateway</h1>
<p align="center">多个账号，一个本地入口。</p>
<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong></p>

在本机统一管理多个 [InstaBox](https://instabox.sh) 账号。可以按 GPU 型号找机器、按名称执行命令、传输文件和查看后台任务。网关在本地加密保存上游 API Key，Codex 和终端脚本只需使用单独的执行凭据。

![InstaBox Gateway 实例列表与硬件、账号筛选](assets/console.webp)

## 快速开始

### 1. 安装并打开控制台

需要 Python 3.9 或更高版本，推荐 Python 3.11–3.13。

```sh
git clone --branch feat/instabox-upstream-console https://github.com/AllenXiao95/InstaBox-Gateway.git
cd InstaBox-Gateway
python -m venv .venv
```

macOS/Linux 使用 `source .venv/bin/activate` 激活环境，Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`，然后安装并启动。

```sh
python -m pip install .
igw up
```

首次运行时设置并确认至少 12 个字符的存储口令。**`igw up`** 会在后台启动网关，打开已登录的控制台，终端不显示令牌。服务运行期间再次执行会复用同一进程。停止服务后重新启动只需输入一次口令。不需要浏览器时用 `igw up --no-open`。

### 2. 添加账号，选择实例

在 **账号 → 添加账号** 中填写别名和 InstaBox API Key。需要限制访问的机器可加入 **设置** 中的保护清单。登录页的输入框只接受本地管理令牌。

在 **实例** 页按 `/` 搜索机器名、ID、账号别名或 GPU 型号，也可以按账号、硬件、状态和保护情况筛选。点击运行中实例旁的 **执行**，即可在 **执行与记录** 中看到已选目标。输入 `pwd`，按 **Ctrl+Enter** 或 **⌘+Enter** 提交。改变筛选条件不会切换执行目标。还没有机器时，可先[创建实例](#创建与管理实例)。

### 3. 从终端直接运行命令

网关解锁后，先配对一次，再查看账号、实例名称和硬件配置。

```sh
igw-client login
igw-client machines --specs
```

假设账号别名是 `lab`，运行中的实例名是 `build`。将它们换成你的实际名称即可运行。

```sh
igw-client run lab/build -- pwd
igw-client run --json --timeout 180 lab/build -- python3 --version
```

`run` 精确匹配机器名或 ID。名称唯一时可省略 `lab/`，重名时在机器名前加上账号别名或 ID 和 `/` 来限定范围。匹配不唯一、所选范围内清单不完整或仅有缓存、机器受保护或未运行时，命令都不会下发。每次调用会重新查找机器，保留已有的默认工作区。连续操作需要固定同一台机器时，请使用[绑定](#固定目标与文件传输)。

默认分别输出远端 stdout 和 stderr，并保留远端退出码。需要完整响应时加 `--json`。将 `--json`、`--cwd` 和 `--timeout` 放在**机器名之前**。默认超时 60 秒。控制台和 `run` 可设置 1–600 秒，原有同步 `exec` 与 `schedule-exec` 仍限制为 120 秒。

## 创建与管理实例

| 需求 | 控制台操作 |
| --- | --- |
| 创建实例 | 在 **实例 → 创建实例** 中选择账号和模板。使用 GPU 模板时核对型号和数量，可选规格取决于账号与模板。 |
| 调整配置 | 点击实例名或 **•••** 打开详情，选择 **调整配置**。只填写需要更改的项。按平台支持情况，可调整 CPU 和内存、系统盘、数据盘、空闲暂停时间、运行上限及出站网络规则。 |
| 管理状态 | 在详情中启动已停止的实例，或对支持的运行中实例选择 **停止** 或 **暂停**。恢复暂停实例需要所有者策略允许并显式授权。 |
| 等待容量 | 创建或启动 GPU、macOS 实例时可填写排队时长，单位为分钟。在 **队列与快照 → GPU 队列** 查看排队情况。取消排队请在对应实例详情选择 **退出队列**。 |
| 复制实例 | 先 **保存快照**，就绪后在 **队列与快照 → 快照** 中选择 **从快照创建**。GPU 实例须先停止，且快照必须包含两块磁盘。符合条件的非 GPU 实例也可直接 **创建副本**。 |

**确认前请核对账号、机器 ID 和变更内容。** 创建或启动可能产生费用。停止会结束正在运行的进程，调整规格可能触发重启，本界面只支持扩容。出站网络设为“仅允许指定目标”时，域名和 CIDR 允许列表均留空会阻断所有出站连接。取消创建排队可能移除尚未启动的实例。快照和副本可能保留磁盘上的敏感文件。

### GPU 筛选与调度

把 `ACCOUNT_ID` 换成 `machines` 返回的本地账号 ID。`specs` 查询账号允许的规格和空闲策略，`machines --specs` 显示现有机器的实际配置。以下命令依次查询账号规格，探测该账号下至少有两张 L4 的机器，再选一台空闲机器列出 GPU。

```sh
igw-client --account ACCOUNT_ID specs
igw-client --account ACCOUNT_ID resources --gpu l4:2
igw-client --account ACCOUNT_ID schedule-exec --gpu l4:2 -- nvidia-smi -L
```

`resources`、`schedule` 和 `schedule-exec` 均支持 `--gpu 型号[:最少数量]`。型号使用 `spec.gpuType` 中的小写值，数量默认为 1，须为 2 的幂。调度器会在已有运行实例上执行探测命令。指定 GPU 时，只有探测确认没有活跃 GPU 计算进程的机器才会入选。调度器不会创建、启动机器或加入平台队列。

### HTTP 接口

脚本向本机网关的 `/api/v1/` 接口发送 `Authorization: Bearer <执行令牌>`。`/api/admin/` 需要管理令牌或已登录的所有者会话。使用控制台操作时，页面负责确认步骤和会话 CSRF 请求头。

| 方法与本地路径 | 用途 |
| --- | --- |
| `GET /api/v1/machines?specs=1` | 按上游返回情况附加硬件配置和运行信息。省略 `specs` 保持原响应格式。可加 `accountId` 限定账号。 |
| `GET /api/v1/specs?accountId=ACCOUNT_ID` | 查询账号可用配置。 |
| `POST /api/v1/commands` | 同步执行。必须指定 `target`，命令参数在 `argv` 和 `cmd` 中二选一。可选的 `timeoutSeconds` 上限为 600 秒。 |
| `GET /api/admin/compute/{action}` | 可用 `templates`、`queue`、`snapshots`、`snapshot`、`operation`。查询参数须包含 `accountId`。查询单条快照或操作时另传 `snapshotId` 或 `operationId`。 |
| `POST /api/admin/compute/{action}` | 可用 `create`、`configure`、`start`、`suspend`、`stop`、`cancel`、`snapshot`、`fork`。 |

`/api/admin/compute/` 的写请求在 JSON 中传入 `accountId`、`confirm: true` 和对应的 `options`。除 `create` 外均需 `machineId`。每次独立操作使用唯一的 `Idempotency-Key` 请求头，由 8–128 个英文字母、数字、下划线或连字符组成。同一个请求保留原键。**HTTP 202 只表示已受理。** 用返回的 `op_…` ID 查询 `operation`，或点击 **查询原操作**。结果未知时，先检查 **执行与记录 → 最近请求** 和目标实例，避免重复提交。

## 用量与费用

在 **用量与费用** 中选择账号，可查看其工作区的本月用量金额、套餐剩余额度、账户余额和距消费上限的余量。三种余额各自独立。多个账号可能属于同一工作区，页面逐个展示。点击 **查看明细** 可按实例查询本月计算、磁盘和出站流量的目录价。以下截图使用模拟数据。

![工作区用量与费用示例](assets/billing.webp)

- **官方账单** 以 UTC 自然月计，通常每小时更新一次。请核对计费截止时间。横线表示官方未返回该数值。管理会话或管理令牌可访问 `GET /api/admin/usage?accountId=ACCOUNT_ID` 和 `GET /api/admin/usage/machines?accountId=ACCOUNT_ID`。后者支持 `from`、`to`（带时区的 RFC 3339 时间）、`limit`、`offset`。执行令牌无权读取账单。
- **创建前估价** 根据 2026-12-12 的[官方公开单价](https://instabox.sh/docs/account/pricing)估算运行费，GPU 加计 CPU、内存，Mac 优先读取模板租约价格。双 L4 按默认规格每小时约 1.53 美元。估价按所设运行上限展示对应时长的费用，运行时长限制与消费上限分别生效。单机目录价与估算均未扣套餐或余额，也不代表最终实扣。
- **停机后的费用** 仍可能包括超出共享额度的数据盘和未到期的 Mac 最低租期。转到[官方账单页](https://dashboard.instabox.sh/billing)核对工作区后再充值、修改套餐或消费上限。网关只读[官方用量](https://instabox.sh/docs/account/billing)，不会代为执行付款、自动充值或调整预算。

## 本地登录与兼容用法

仍可分步运行 `igw init` 和 `igw serve --open`。**`igw init` 会显示本地管理令牌和执行令牌**，请妥善保管。服务运行时可用 `igw open` 打开控制台，或用 `igw token admin` 获取手工登录令牌。启动时不读取 `.env` 文件。

浏览器使用 60 秒内有效的一次性票据登录。会话最长八小时，退出或服务重启后失效。顶栏可切换 **English / 简体中文**。同步输出仅保留在当前页面内存中，后台任务日志保留在目标机器。上游可能保存命令历史，请勿在命令中传入密钥。

配对时只将执行凭据和本地配置写入应用数据目录中仅所有者可读的文件。自定义数据目录时，两端使用相同的 `--data-dir`。自定义端口时按实际地址配对，例如 `igw-client --url http://127.0.0.1:18762 login`。`IGW_URL` 优先于配对地址，未配对时默认使用 `http://127.0.0.1:18761`。`IGW_TOKEN` 优先于配对令牌，两者均无时提示输入。`igw-client logout` 删除本地配置，共用执行令牌仍然有效。

## 固定目标与文件传输

```sh
igw-client machines
igw-client select
```

`select` 按账号优先级选择符合条件的运行实例，返回 `binding.id`。后续操作将 `BINDING_ID` 替换成这个值。上传示例需要本地已有 `hello.txt`。

```sh
igw-client --binding BINDING_ID exec -- printf hello
igw-client --binding BINDING_ID upload ./hello.txt /data/home/igw-workspaces/demo/hello.txt
igw-client --binding BINDING_ID download ./received.txt /data/home/igw-workspaces/demo/hello.txt
```

显式选机使用 `igw-client --account ACCOUNT_ID --machine MACHINE_ID select`。将大写占位符替换成返回的 ID。命令保留远端退出码，下载默认不覆盖已有本地文件。

大文件下载采用流式传输。`--sha256` 可校验可信摘要，`connection-info` 用于重新读取 SSH 连接信息。

```sh
igw-client --binding BINDING_ID download ./package.tar.gz /data/home/igw-workspaces/package.tar.gz --sha256 EXPECTED_SHA256
igw-client --binding BINDING_ID connection-info
```

首次绑定会读取并缓存 SSH 地址、端口、用户名和主机 CA 等元数据，`connection-info` 可重新读取。此过程不签发登录凭据、不建立 SSH 连接，也不代表 SSH 可达性已经验证。缺少 SSH 权限不会阻断绑定或独立的 HTTP 能力。

下载先写入目标目录中带随机名称的 `.part` 文件，收齐声明的字节并通过指定摘要校验后才生成目标文件。中断或摘要不匹配时保留临时文件，暂不支持自动续传和 HTTP Range。`--timeout` 指定 socket 无数据超时，默认 75 秒。单次下载总时长最多两小时。未指定 `--sha256` 时只计算摘要，不代表已与来源校验。

对应接口为 `POST /api/v1/bindings`、`POST /api/v1/exec`、`GET/PUT /api/v1/file` 和 `GET /api/v1/connection-info`。文件与连接信息接口均可使用绑定或显式账号及机器 ID。

## 跨账号空闲调度

选择空闲机器执行短命令时使用 `igw-client schedule-exec`。需要自行管理租约时，使用 `igw-client schedule --lease-seconds 900`，保存返回的 `binding.id` 和 `lease.id`。可通过 `lease-renew` 续期或 `lease-release` 释放，详见[调度接口与探测规则](README.md#experimental-idle-aware-cross-account-scheduler)。

无效命令会在资源查询、探测和分配前被拒绝。分配后出错时，检查 `error.scheduling` 或 CLI 标准错误中的 `leaseId`、`bindingId` 和 `leaseReleased`。如果整个响应丢失，无法从这些字段找回租约。释放租约不会终止远端命令。结果不明时先核实机器状态，避免重复执行。

## 工作区与后台任务

选择绑定后保存工作区，将 ID 和路径替换为实际值。以下执行示例假设项目内已有对应脚本。

```sh
igw-client --binding BINDING_ID workspace add --name demo --remote-root /data/home/igw-workspaces/demo --local-root "$PWD"
igw-client workspace list
igw-client use WORKSPACE_ID
igw-client exec -- pwd
igw-client test -- python3 -m unittest
igw-client git -- status --porcelain=v1
igw-client upload ./hello.txt hello.txt
```

配置会补充固定工作区。远端文件路径相对于 `remoteRoot`。本地上传/下载路径必须在 `localRoot` 内。受管执行检查真实 cwd 与仓库根。Git 查询支持 `status --porcelain=v1`、`diff --stat`、`rev-parse HEAD`。兼容的原始 binding 接口不自动获得工作区约束。

```sh
igw-client task start --submission-id demo-build-001 --argv '["python3","build.py"]' --preflight-argv '["python3","preflight.py"]' --verify-argv '["python3","verify.py"]' --resume-argv '["python3","build.py","--resume"]'
igw-client task status TASK_ID
igw-client task logs TASK_ID --channel stdout --offset 0
igw-client task cancel TASK_ID
igw-client task resume TASK_ID --submission-id demo-resume-001
igw-client task verify TASK_ID --submission-id demo-verify-001
```

也可以用 `exec` 提交简单的后台命令。

```sh
igw-client exec --mode background_task --submission-id demo-build-002 -- python3 build.py
```

提交经过预检及短暂启动确认窗口后返回任务 ID 和 dispatch 状态。启动响应丢失时，复用**原提交 ID** 或查询原任务，不使用新 ID 重试未知写操作。`resume` 只接受提交时声明的检查点续跑命令，在原工作区和机器创建关联的新尝试。未配置验证命令时，退出 0 只表示执行成功，不表示产物已经验证。

要监视已有的 Builder，可用 `task watch` 只读接管，无需重新启动。

```sh
igw-client task watch --submission-id existing-build-001 --status-path work/state/run.json --stdout-path work/logs/build.log
igw-client task events
```

接管任务只读，验证结果标为生产者报告。控制操作继续使用原 Builder。日志每次最多 64 KiB，用返回的 offset 继续读取。监视由本地 Gateway 完成，不占用 Codex 轮次。停止 Gateway 只停止监视，重新启动并解锁后按原任务对账。不自动唤醒机器、重放任务或清理资源。

普通后台任务应在执行器下以前台方式完成实际工作。如果 Builder 的 `start` 自行脱离并启动另一个进程，应使用 `task watch` 监视其状态，不能把启动命令成功当作构建完成。

完成、失败和阻断事件显示在“后台任务”。macOS 从本地服务提交桌面通知，实际显示受系统权限和勿扰模式影响。Linux 有 `notify-send` 时尝试发送，Windows 桌面通知暂不可用。不可用状态会记录到事件中，任务结果保留。提醒不依赖打开浏览器，也不会自动启动 Codex 新轮次。

## 文件浏览与 Google Drive

打开控制台的 **文件管理**，在左侧浏览网关所在电脑的目录，在右侧选择运行中的 InstaBox 机器并浏览 `/data`。无需登记工作区，不受执行用 `fileRoot` 限制。两侧支持独立路径跳转、上一级和分页。点击远端文件的 **下载到左侧**，文件将写入受理时左侧所在的目录。

下载由本地 Gateway 后台进行，关闭网页或切换机器不影响已受理传输。页面显示字节进度、结果及收到内容的 SHA256。使用有界缓冲区，不设 Gateway 单文件大小上限，不覆盖已有文件。失败的临时文件不发布。停止 Gateway 会中断传输，暂不支持 Range/自动续传。目录不打包、不跟随远端符号链接、不主动恢复机器。机器保护清单始终生效。

本机目录浏览、远端 `/data` 浏览和本地下载接口位于 `/api/admin/files/`，仅管理会话/管理 Token 可访问。执行客户端的 `fileRoot` 与固定工作区限制保持不变。

私有 Google Drive 使用 Google 网页 OAuth 授权。应用身份配置完成后，点击 **登录 Google** 即会打开官方授权页。完成、拒绝或过期都会自动更新到控制台，无需手动刷新。新标签页被拦截时，使用 **继续 Google 授权** 链接。配置成功后高级设置默认收起，正常使用不需要重复上传客户端 JSON。

首次配置由应用维护者完成一次。当前源码不包含真实 OAuth 应用凭据。尚未配置时，控制台会明确提示并提供 **配置 Google 登录 → 维护者设置（高级）**。

1. 打开 [Google Cloud Drive API 页面](https://console.cloud.google.com/apis/library/drive.googleapis.com)，创建或选择自己的项目并启用 **Google Drive API**。
2. 在 **Google Auth Platform** 配置 **Branding**（应用名、支持及联系邮箱）、**Audience**（个人 Google 账号选择 External，测试阶段把自己的邮箱加入 Test users）和 **Data Access**。递归读取申请 `https://www.googleapis.com/auth/drive.readonly`。向所选文件夹新增上传时，Gateway 会另行请求 `https://www.googleapis.com/auth/drive.file`，并需要在同一项目启用 **Google Picker API**。
3. 在 [Clients](https://console.cloud.google.com/auth/clients) 创建 **Desktop app** 类型的 OAuth 客户端，下载 JSON。不要选择 Web application，也不要把 JSON、Client Secret 或 Google 令牌放入 Git。
4. 将 JSON 存在仓库外，在控制台高级设置中导入一次。配置和令牌会存入现有本机加密存储。这一步不会代替 Google 网页授权。
5. 点击 **登录 Google**，在 Google 网页选择账号并授予读取权限。返回控制台后浏览“我的云端硬盘”或“与我共享”，批准具体文件/目录。设置上传文件夹时会再次进入 Google Picker，只授权原账号和原目标文件夹。

维护者也可在首次启动时预配置应用，省去网页 JSON 导入。在 macOS/Linux 上，请使用自己的仓库外绝对路径。

```bash
chmod 600 /absolute/private/google-drive-client.json
IGW_GOOGLE_OAUTH_CLIENT_FILE=/absolute/private/google-drive-client.json igw serve --open
```

如果本机需要 `IGW_UPSTREAM_PROXY`、`SSL_CERT_FILE` 等已有设置，在原启动命令中同时保留它们。预配置文件必须位于 Git 仓库外，且在 POSIX 系统上权限为 0600。Windows 应限制其 ACL。启动时只在尚无本地 OAuth 配置时导入，已有配置与连接不会被环境文件覆盖。成功导入后保存在加密存储中，后续启动无需再次传入。文件不可用时只阻止 Drive 登录，其他 Gateway 功能继续可用。

同一个维护者注册的应用可以供其获准用户授权，不要求每位使用者自行创建 Google Cloud 项目。每个本地 Gateway 仍需获得维护者提供的应用配置。公开分发和受限权限的验证要求请以 [Google OAuth 政策](https://developers.google.com/identity/protocols/oauth2/policies)及 [Drive 权限说明](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)为准。测试模式或组织策略可能限制可登录账号。

支持按需在线读取、单文件下载、后台递归快照到固定工作区，以及向批准文件夹新增本地文件。受信执行客户端只能访问已批准的内容，无法取得 Google 令牌。没有覆盖、删除和移动入口。

`drive.readonly` 在 Google 授权层可读取整个 Drive，所选范围限制由 Gateway 实施。`drive.file` 本身还允许修改应用获准访问的文件，但 Gateway 仅允许新增文件。目标目录仍受 Google 权限约束。拒绝时明确失败，不自动扩大 scope。断开连接会清除本地令牌，Google 账号侧授权需在其安全设置中撤销。在线读取由本地 Gateway 直接连接 Google，只有快照才会进一步发送到 InstaBox 工作区。

**不设 Gateway 单文件大小上限**。读取和网关上传采用流式处理，Google 上传使用 resumable 分块会话。Google 自身的导出限制、上游配额、可用磁盘及空闲超时仍适用。文本预览最多显示 256 KiB，完整文件仍可下载。Docs 导出 TXT、Sheets 导出 XLSX、Slides 导出 PDF。在线读取不保存磁盘副本，不提供透明挂载或在线文档编辑器。Shortcut 不跟随，“与我共享”的内容仍受拥有者下载限制。Shared Drives 尚未单独实机验收。

快照由本地 Gateway 的后台线程传输，固定到远端工作区 `inputs/google-drive/<任务ID>/`，保存来源和 SHA256 清单。关闭页面不取消。停止本地服务会中断传输，重启后需显式续跑并校验已有文件。上传结果未知时保留原 Drive file ID 和加密的续传会话。使用同一文件、同一 Idempotency-Key 重新提交，会先查询 Google 已接收偏移，只补传缺失分块。也可先核对已完成的原上传。浏览器仅在当前页面保留同一文件的请求键，脚本需自行保存稳定请求键。若会话 URL 在记录前丢失，应先人工核对，不盲目新建。上传校验和快照使用本地私有临时文件暂存，需要足够本地磁盘。传输后自动清除暂存。

HTTP 脚本沿用现有本地鉴权。执行接口提供 `/api/v1/drive/selections`、选择范围内的 `/files`、`/content`，以及 `/api/v1/drive/imports` 和向选择目录的 `/upload`。连接设置、全盘元数据浏览、选择批准仅开放给管理入口。快照/上传需要稳定 `Idempotency-Key`。目录浏览提供 `/api/v1/persistent-files` 与 `/api/v1/workspaces/{id}/files`，下载提供 `/api/v1/persistent-file` 与现有 `/api/v1/file`。完整参数见英文 README 的接口表。

Google 集成本地测试使用模拟响应。真实 Google 登录、私有 Drive 传输和远端目录浏览仍待实机验证。

## 使用边界

- 应用数据保存在仓库外。macOS 默认目录为 `~/Library/Application Support/InstaBoxGateway`，Linux 为 `$XDG_DATA_HOME/instabox-gateway`（默认 `~/.local/share/instabox-gateway`），Windows 为 `%LOCALAPPDATA%\InstaBoxGateway`。可用 `igw --data-dir PATH ...` 指定。
- 启动时可用 `igw up --port 18762` 指定端口，仅支持本机回环地址。
- 新启动的服务可直接使用 `igw status`、`igw stop`，无需再次解锁。它们校验所有者权限文件中的服务身份。旧实例回退到口令控制。停止 Gateway 不会停止上游机器或进程。前台运行使用 `igw serve --foreground`。后台模式不安装开机自启服务。
- 机器共享使用，不提供独占租约。已有绑定不会静默切换账号或机器。
- 恢复需要所有者策略和客户端显式许可。查询不主动恢复机器，但仍存在平台隐式唤醒竞态。
- 请求超时不保证后台进程已终止。结果未知的写操作不会自动重放。
- 文件上传和下载均采用流式传输，不设 Gateway 单文件大小上限。路径须在配置的根目录内。这项路径约束不构成 Shell 或符号链接的文件系统沙箱。
- 工作区约束防止误操作。任意 Shell、Docker 和 Codex 直接使用的本地工具仍受各自 OS 权限控制，不自动同步文件。远端工作区的 `.igw/` 保存执行器、状态和日志。应用凭据与客户端配置保存在仓库外。命令参数及日志不要包含秘密。
- 本地测试使用模拟上游响应。真实 InstaBox GPU 创建和后台任务仍需实机验证。桌面通知是否显示取决于系统及权限设置。

## 目录结构

```text
instabox_gateway/       Python 服务、CLI、客户端及网页资源
tests/                  自动化回归测试
assets/                 控制台预览图
.github/workflows/     包检查
pyproject.toml         安装与包元数据
MANIFEST.in            源码发行包边界
README.md              英文介绍与用法
README.zh-CN.md        中文介绍与用法
```

在仓库根目录运行 `python -m unittest discover -s tests -v` 即可执行已纳入版本控制的测试。测试不随运行包分发。请勿把凭据、本地报告和运行数据提交到 Git。

## 许可

[MIT](LICENSE)。本项目为独立社区项目，与 InstaBox 官方无隶属关系。
