# AGENTS.md — 动手改这个项目之前

本文件是给协作者（人或编码代理）的工程规约，只写**从代码里看不出来**的东西：
某个写法为什么是错的、哪条不变量一旦被破坏就会把已修过的缺陷重新引入。

本项目（LunarShroud）是一个 **AI 全能工作台兼本地模型启动器**：本地 Chat、
Agent 工具（16 个内置 + MCP 服务器 + 本地工具包）、知识库/RAG 与 llama.cpp
启动器共用同一套回环、令牌与批准边界。"启动器"只是这个产品的一半，另一半是
"工作台"——动手前先读 §4 的产品边界。

> 裁判是测试与门禁，不是文档。包括本文件，也包括 `docs/SECURITY_MODEL.md`——
> 那份文档描述的是**意图**，在它的每条断言被测试钉住之前，请当作未验证。
> 本项目此前的三个 P1 安全问题，全都属于"文档写了、代码没做"。

## 0. 两件必须先读的事

| 要做的事 | 先读 | 为什么 |
|---|---|---|
| `git commit` / `git push` | **[GIT_PUSH_GUIDE.md](GIT_PUSH_GUIDE.md)** | 双树结构、三条门禁、提交信息不能用 `-m`、`github\` 里不能跑 pytest |
| 发版 / 改 `release.yml` | **[RELEASE_GUIDE.md](RELEASE_GUIDE.md)** | 发布链路平时不跑，它的缺陷不会在 CI 日常红点里出现；2026-11-05 首次发版连挂三次 |

这两份是**操作手册**（怎么做），本文件是**不变量清单**（为什么不能那么做）。
发布流水线约 25–35 分钟且无法本地完整复现，读一遍手册比反复试错省下的是小时级
的时间和 token。

## 1. 改完必须跑的三条命令

```bash
python -m pytest backend/tests -q          # 全量后端测试
python -m ruff check backend tools         # lint
python tools/check_release_mirror.py       # 发布镜像门禁（见 §3）
```

前端另有 `cd ui && npm test`（vitest）与 `npm run test:browser`（Playwright，需要真实后端，
见 §6）；Rust 侧 `cargo test`（在 `src-tauri/`，`CARGO_TARGET_DIR` 指到仓库外）。

**"CI 绿"不等于"能跑"。** CI 的 PowerShell 步骤用 `shell: pwsh`（PowerShell 7，
强制 UTF-8），而用户机器上默认是 Windows PowerShell 5.1。已有真实教训：一个
`.ps1` 在 5.1 上直接跑不起来，CI 全程无感（见 §2.8）。凡是**用户会手动执行**的
脚本，必须用 `powershell.exe` 实测过，不能只用 `pwsh` 验证。

## 2. 不变量清单

每条格式：**规则 → 为什么 → 已被哪个测试钉住**。破坏前两条不会立刻报错，
破坏第三条会。

### 2.1 绝不用裸名解析可执行文件

`llama_server_path` 的默认值必须是**空字符串**。任何非空默认值都会让一个从未被
用户选择过的裸文件名进入解析流程，而解析的第一站是应用目录——打包态下那就是
**用户可写的安装目录**，于是每次启动、零交互地执行一个别人能写入的路径。

同理：所有系统工具（`taskkill.exe`、`nvidia-smi.exe`）必须走
`server_probe.system_tool()` 的 System32 绝对路径；`PATH` 查找必须跳过空条目
（空条目 = 当前目录）。找不到时**禁用该功能**，绝不退回裸名 ——
`nvidia-smi` 现在返回 `None` 并跳过 GPU 指标，而不是按搜索序执行应用目录里的
同名文件（`test_regressions.py::test_nvidia_smi_is_resolved_to_an_absolute_path_or_disabled`）。

*为什么*：Windows 的 exe 查找顺序里 CWD 与应用目录都优先于 System32，
这是 Linux 安全直觉最容易翻车的地方。
*钉它的测试*：`test_regressions.py` 里的 CWD 植入件拒绝、空默认值行为、
`Popen` 确实收到 `cwd=` 与过滤后的 `env=`。

补充（2026-10-18）：`system_tool()` 取不到系统目录时返回 `None`，调用方必须
**禁用**该工具；Rust 外壳用 `GetSystemDirectoryW` 而不是 `SystemRoot` 环境变量。
`which_on_path()` 跳过相对 `PATH` 项；`probe_server()` 只按应用目录/PATH 解析
相对名，解析失败返回"未探测"，绝不相对 CWD 执行。
钉它的测试：Python 的 `test_system_tools_are_disabled_when_the_system_dir_is_unavailable`、
`test_which_on_path_ignores_relative_path_entries`、
`test_probe_server_never_executes_a_relative_name_from_cwd`；Rust Windows 侧的
`system_tools_are_resolved_inside_system32` 与
`missing_system_tools_are_disabled_instead_of_falling_back_to_a_bare_name`
（`system_tools_are_disabled_without_systemroot` 在 Rust 里是 `cfg(not(windows))`，
只验证非 Windows 的编译期分支，不能当 Windows 证据）。

### 2.2 会话令牌不得发给"尚未确认是谁"的对端

就绪探测走 `/api/system/ready?session=<session_id>&nonce=<nonce>`：它**不要
令牌**；后端回答 `proof = HMAC-SHA256(token, "lunarshroud-ready-v1:" + nonce)`。
外壳必须校验 `proof`，在通过之前不得把 `X-LunarShroud-Token` 交给前端或任何
对端。

**`session_id` 不能当身份证明**：它就在外壳发出的请求 URL 里，任何收到请求的
本地进程都能原样回显。早期实现正是用"后端回显 session_id"来认人，于是一个抢先
绑定端口的进程只要回显就会通过，随后拿到 WebView 发来的令牌。只有持有令牌的
后端才能对**新的** nonce 算出正确摘要。

同理，每一代后端重启都必须换发新的 `session_id` 与令牌，且
`get_backend_session` 在新一代通过 HMAC 校验前必须返回空；Tauri 模式下的前端
不得在拿不到已验证会话时回落到硬编码端口 —— 那正是"把令牌送给占端口的人"。

*为什么*：Windows 回环端口**不按用户隔离**，任意本地进程都能占住该端口；
拿到令牌即可 `PUT /api/system/config` 改 `llama_server_path` → 以受害者身份
执行任意程序。
*钉它的测试*：`test_auth_coverage.py`（路由逐个扫：无令牌必须 401、有令牌必须
非 401，豁免名单是冻结集合）、`test_regressions.py` 的就绪 HMAC/非 ASCII 输入
用例、`src-tauri/src/lib.rs` 的 `readiness_proof_is_hmac_sha256_over_context_and_nonce`、
`forged_peer_echoing_the_session_id_is_rejected`、
`session_is_not_exposed_until_a_generation_is_verified` 与
`readiness_probe_carries_a_nonce_but_never_the_token`。

### 2.3 `extra_args` 是能力，不是越权入口

受管参数 `host` / `api_key` / `port` / `path` / `log_file` **不得**被
`extra_args` 覆盖，且在**导入预设时**就要拒绝（不能只在启动时拒）。

*为什么*：一条 `--host 0.0.0.0` 就能击穿代码自己声明的安全边界
（非回环地址必须配 `api_key`）。
*钉它的测试*：`param_builder.find_forbidden_extra_args`、`preset_store` 导入校验。

### 2.4 子进程环境必须剥掉 `LUNARSHROUD_*`

`server_probe.sanitized_child_env()` 大小写无关地清除全部 `LUNARSHROUD_*`
变量；`process_manager._child_env()` 委托给它。**任何**会启动子进程的路径都要
用它：llama-server 启动、能力探测（`--help` / `--version`）、`nvidia-smi`
采样、`taskkill`。

*为什么*：`llama-server` 是第三方二进制、探测目标还是用户可配置的任意路径，
它们都不该拿到启动器的会话凭据——一次任意文件执行就能从"当前进程"升级为
"跨启动持久化"。探测路径曾漏传 `env=`，启动路径剥了、探测路径没剥，等于白剥。
*钉它的测试*：`test_regressions.py` 的 `Popen`/`_child_env` 用例、
`test_server_probe.py::test_probe_child_process_never_inherits_the_session_token`。

### 2.5 脱敏是**内容级**的，不是按键名的

`scrub_sensitive_params` 对任何包含 `--api-key` 的字符串值做整段清洗。
只按参数名脱敏会漏：密钥藏在 `extra_args` 里就会被明文写进 `history.db`
和 `presets/*.json`，并能经 export 附件外泄。

### 2.6 GGUF 解析必须有预算

字节预算 + KV 条数上限 + **数组嵌套深度上限**，且异常面必须覆盖
`RecursionError` / `struct.error` / `OSError`。一个畸形文件不得让任何接口 500，
更不得拖死扫描循环——解析失败返回 `None`，调用方跳过该文件。

### 2.7 WebSocket / CORS 的可信来源必须随 `launcher_port` 派生

`main.trusted_origins(port)` 由生效端口构造；`launcher_port` 是用户可改的。

*为什么*：把默认端口写死进信任表，改过端口的人在源码运行通道里**每个 WebSocket
都被 403 拒掉**，而 HTTP 同源不受影响——界面看着完全正常，只有实时推送死了。
*钉它的测试*：`test_regressions.py` 的 `test_ws_trust_follows_the_configured_port_not_the_default`
（走真实调用链，不走纯函数——只测纯函数的话，把端口写死在调用点上照样全绿）。

### 2.8 PowerShell 脚本的两条硬规则

- 含非 ASCII 注释的 `.ps1` **必须带 UTF-8 BOM**。5.1 没有 BOM 就按机器 ANSI
  代码页（中文 = GBK）解码，注释会**吞掉紧随其后的代码行**且不报语法错。
- `param()` 的默认值里**不得用 `$PSScriptRoot`**（5.1 求值默认值时它是空的）。
  要默认路径就进函数体再解析。
- 用户脚本**不得依赖可能受继承 `PSModulePath` 影响的 cmdlet**（典型：
  `Get-FileHash`）。从 PowerShell 7 启动 `powershell.exe` 时，5.1 会继承 7 的
  模块路径，`Microsoft.PowerShell.Utility` 可能不自动加载，脚本在用户机上直接
  报 `CommandNotFoundException`；而手工从别的 shell 运行又可能看不到。哈希用
  .NET `System.Security.Cryptography.SHA256` 计算（见 `tools/Backup-UserData.ps1`）。

*钉它的测试*：`test_portable_runtime.py::test_non_ascii_ps1_scripts_declare_utf8`、
`test_portable_runtime.py::test_user_data_backup_and_restore_round_trip`
（后者经 pytest 继承的 PowerShell 7 环境启动 5.1，能复现模块路径问题）。

### 2.9 实例重启按**链根**串行

`restart_instance` 必须先锁 `chain_root` 那一代，再沿 `replaced_by` 往下锁；
对着已被替换的旧 ID 重启应当是**空操作**（返回当前存活的那一代）；
停止失败（`FAILED`）且**进程句柄仍存活**时**必须拒绝**启动新一代；已经退出的 FAILED 实例允许重启。

*为什么*：只锁"被点名的那一代"是不够的——从下游 ID 进来的重启不碰上游锁，
结果是两条实例记录同时 `running`、同时占同一个端口、两个服务进程并存。
而"停止失败就别再启"这条不变量不能靠端口实测兜底：那是个连带的、
报"端口被占用"的巧合，自动分配端口时根本不成立。
*钉它的测试*：`test_e2e_smoke.py` 的三条重启并发测试（真子进程）。

### 2.10 回环探测不得经过代理

后端实例健康探测（`ProcessManager._probe_health`）必须带 `trust_env=False`；
外壳的就绪探测（`wait_backend_ready`）必须 `.no_proxy()`。

*为什么*：`httpx` 默认读取 `HTTP_PROXY`/`HTTPS_PROXY`，在 Windows 上还会回退到
注册表里的系统代理。用户开着 Clash/V2Ray 但代理尚未启动时，发往
`127.0.0.1:<port>/health` 的请求会被送进死代理并超时 —— llama-server 明明已就绪，
界面却报 "startup timed out"。回环流量不属于任何代理的管辖范围。
*钉它的测试*：`test_regressions.py::test_health_probe_never_uses_an_environment_proxy`
（把代理指向一个没人监听的端口，断言探测仍成功）。
Rust 侧的 `.no_proxy()` 没有可离线单测的接缝，2026-10-17 用死代理环境启动真实
打包对做了端到端验证。

### 2.11 启动时必须收口上一进程的未完成历史

`lifespan` 必须调用 `history_store.mark_unfinished_as_interrupted()`，把
`starting` / `running` / `stopping` 的记录改成 `interrupted`；`stopped_at` 与
`duration_seconds` 保持 NULL（真实停止时间未知，不能编）。

*为什么*：外壳关闭窗口时通过 Job Object 直接终止后端，FastAPI 的 lifespan
shutdown 钩子**不会执行**。没有收口的话，历史页会永远把早已不存在的实例显示成
"运行中"（实测发布库里躺着数周前的 `running` 记录）。
*钉它的测试*：`test_reliability_features.py` 的
`test_unfinished_history_rows_are_marked_interrupted` 与
`test_backend_startup_reconciles_unfinished_history`（后者走真实 lifespan，
防止只测纯函数）。

### 2.12 损坏的启动数据必须隔离重建，不能拖死启动

`config.json` 解析失败要备份为 `config.json.corrupt` 后用默认值继续；
`history.db` 被 SQLite 判定为损坏（`file is not a database` / `database disk
image is malformed`）时，必须把主库和 `-wal`/`-shm` 一起改名为
`history.db.corrupt*`，再建新库。锁冲突、权限错误不得误判为损坏，仍要原样
抛出。

*为什么*：2026-10-17 故障注入把非 SQLite 文件放进 `history.db`，打包后端在
lifespan 的 `init_db()` 抛 `DatabaseError`，进程以 exit 3 退出，用户只看到
"后端启动失败"；一个可选的历史库不该让整个启动器不可用。
*钉它的测试*：`test_reliability_features.py::test_corrupt_history_database_is_quarantined_and_rebuilt`
与非 SQLite 文件的版本并列的
`::test_data_page_corruption_is_quarantined_not_just_non_sqlite_files`
（合法头 + 坏数据页 —— 只建表不读页时它会漏过，启动后 history 才 500）。

### 2.13 部署脚本的相对路径按 PowerShell 位置解析

`Publish-PortableRuntime.ps1` 的 `-Destination` / `-BackupDirectory` 若是相对
路径，必须用 `Get-Location` 拼接后再 `GetFullPath`，不能只调用
`[IO.Path]::GetFullPath($relative)`。

*为什么*：PowerShell 的 `Set-Location` 与 .NET 的 current directory 可能不一致。
2026-10-17 实测 `-Destination .` 把新对部署进了 `src-tauri\`（并把桌面快捷方式
指过去），而工作区根目录仍是旧对。
*钉它的测试*：`test_portable_runtime.py::test_deployer_resolves_relative_destination_from_powershell_location`
（故意让 PowerShell location 与进程 cwd 不同）。

### 2.14 停止/终结路径的三条铁律

1. **stdout 管道只能由读它的那个线程关闭**。读线程阻塞在 `for line in stream`
   时握着 IO 锁；任何其他线程（停止路径、监控线程的 finalize）调 `close()`
   都会与它互等，把停止请求永久挂死。
2. **`taskkill` 返回非 0 不得当作"已杀掉"**。它会被安全软件/组策略拦截；
   必须落到 psutil 树杀（按父子关系，不依赖 taskkill 的权限模型），再退回
   直接 `kill()`。
3. **终止失败必须保留进程句柄与端口预留**，并允许再次 stop。把 `process`
   置 `None` 等于丢掉唯一能杀它的句柄；提前 `_release_port` 会让端口被分配给
   下一个实例。`remove_instance` 在仍有活进程时必须拒绝。
4. **端口预留按所有者释放**。重启会复用同一个 `(host, port)`；旧一代的监控
   线程/终态剪枝不得删除新一代的预留。只有确认没有其他
   `starting`/`running`/`stopping` 实例拥有该键、且本进程已死亡时才
   `discard`；监控线程在 stop 期间被唤醒但进程未死时，不得伪造 `STOPPED` 或
   释放端口。钉它的测试：`test_port_reservation_survives_the_old_generations_stale_release`、
   `test_release_port_keeps_reservation_while_the_process_is_alive`。

*为什么*：以上三条任一被破坏，表现都不是报错而是"停止按钮没反应 / 历史里
一直是 FAILED / 端口占着却没人能停"，而且只在 taskkill 被拦或进程受保护时
才出现 —— CI 默认环境里看不到。
*钉它的测试*：`test_regressions.py::test_finalize_never_closes_a_pipe_owned_by_the_reader_thread`、
`::test_taskkill_nonzero_exit_falls_back_and_kills_the_whole_tree`、
`::test_failed_termination_keeps_the_live_handle_and_reserved_port`。

### 2.15 后端是 onedir，部署必须整目录


PyInstaller 的 onedir 产物（由 `backend.spec` 写进后端的 `dist/` 目录，
**构建输出，不在仓库里**）中，`backend.exe` 与同目录的 `_internal/` 是一个
不可拆分的运行时。`src-tauri/build.rs` 与 `Publish-PortableRuntime.ps1` 都必须
整棵复制并逐文件校验；只复制 exe 会得到一个启动即失败的 sidecar（找不到 Python
运行时），而用户只会看到"后端启动失败"。部署脚本还必须**拒绝**缺少
`_internal/` 的构建，并在换入/校验失败时恢复旧的 launcher/backend/runtime 三段
（不能留下"新 exe + 旧运行时"的混合对）。

**安装包通道已于 2026-11-05 移除**（见 §4），因此 `src-tauri/nsis/hooks.nsh` 与
`tauri.conf.json` 的 bundle resources 都不再存在，`build.rs` 也不再往
`src-tauri/backend/` 做 staging 副本。`bundle.active` 为 `false`，发布工作流
用 `--no-bundle` 构建设计产物：任何重新引入安装包的改动都必须同时恢复卸载钩子、
沙箱目录权限与安装/卸载往返验收，否则就是在分销一条没人验收的链路。

*为什么*：onefile 每次启动要解压 ~20 MB 到 `%TEMP%`，在用户的临时目录被
重定向/只读/安全软件拦截时，PyInstaller 只弹 "Could not create temporary
directory!" 然后挂住，启动器拿不到可读原因；强杀还会在 Temp 里留下解压目录
（实测 167 个、2.2 GB）。onedir 不走临时目录，在 `TEMP` 指向不存在路径时仍能启动。
*钉它的测试*：`test_portable_runtime.py::test_portable_runtime_deployer_copies_the_onedir_runtime`
（真实 PowerShell 5.1、含子目录与逐文件哈希）；`build.rs` 在 release 缺目录时
直接 panic；`test_packaging_contracts.py::test_build_rs_does_not_stage_a_bundle_resource_copy`
钉住 staging 副本不会被重新引入。

### 2.16 数据/日志目录必须"可写才用"

打包态的 `DATA_DIR` 不能直接信任 `%APPDATA%`：启动器可能被沙箱/受限令牌拉起
（实测 `%APPDATA%\LunarShroud\logs` 上只有 `CodexSandboxUsers:(RX)`），此时
`configure_file_logging`/历史库会抛异常，uvicorn 以 **exit 3** 退出，而用户和
启动器都看不到日志。正确行为：按 `%APPDATA%` → `%LOCALAPPDATA%` →
`%USERPROFILE%` → 应用目录顺序探测**实际可写**的目录；日志文件打不开只能降级，
不能让 lifespan 失败。启动器侧同样要回退日志/临时目录，并在 exe 旁写
`launcher-boot.log`、把后端 stderr 落到 `backend/backend-child.log`。

*钉它的测试*：`test_regressions.py::test_frozen_data_dir_falls_back_when_appdata_is_unwritable`；
打包态探针把 APPDATA/LOCALAPPDATA/USERPROFILE/TEMP/TMP 全部指向一个文件仍能
`backend ready`。

### 2.17 单实例：第二次双击不得再起一套后端

启动器必须持有会话级命名互斥体（`Local\LunarShroud-SingleInstance`）；检测到
已有实例时，优先 `ShowWindow(SW_RESTORE)`+`SetForegroundWindow` 把已有窗口拉到
前台并退出，找不到窗口才弹"已在运行"提示。创建窗口前后都要写
`launcher-boot.log`（`creating`/`created`/`hwnd visible_before/after`），窗口构建
报错要显式弹窗，不能把进程留在事件循环里变成"看不见的僵尸"。

*为什么*：用户连续双击两次时，第二个后端抢不到 17520，uvicorn 以 **exit 3**
退出，启动器弹"后端进程启动失败"；而第一个实例其实窗口已经建好，只是没有前台
显示。用户只会看到那个误导性的错误弹窗（实测 2026-10-18：第一次 13:45:48
`backend ready`，第二次 13:46:14 `bind 10048`）。
*钉它的测试*：`src-tauri/src/lib.rs` 的 `acquire_single_instance`（含 LastError
清零，避免误判）；打包对实测第二次启动只剩一套 `LunarShroud.exe`/`backend.exe`，
`launcher-boot.log` 记录 `setup: main window created`。

### 2.18 WebView2 数据目录必须显式放可写位置

`WebviewWindowBuilder` 必须 `.data_directory(<exe_dir>/webview2-data)`。不能依赖
Tauri 默认的 `%LOCALAPPDATA%\<identifier>`：受限令牌/沙箱下该目录创建会被拒绝，
`CreateCoreWebView2Environment` 返回 `os error 5`，窗口建不出来，进程却留在事件
循环里——用户看到的是"双击没反应"，再点一次就变成 17520 端口冲突的
"exit code: 3" 弹窗。`launcher-boot.log` 的 `setup: main window created` +
`hwnd=... visible_before/after` 是这条路径的验收证据。

*钉它的测试*：`/RL LIMITED` 计划任务启动打包对，boot log 记录
`setup: main window created`、`visible_before=true/visible_after=true`，后端日志
出现 `WebSocket /ws/instances [accepted]`。

### 2.19 配额已满时不得静默删除用户内容

聊天、单会话消息、提示词库达到固定上限时，必须返回可读的 4xx 并保持旧数据不变；
允许“最后一条 assistant 回复”完成当前 user 轮次，但不能为了腾位删除旧会话/旧消息。
前端必须把这条错误经 `localizeBackendError` 呈现。

*为什么*：静默 LRU 淘汰会在用户没有删除操作、也没有提示的情况下永久丢失聊天记录。
*钉它的测试*：`test_chat_store.py` 的 `test_message_cap_refuses...`、
`test_conversation_cap_refuses...`、`test_assistant_can_complete...`、
`test_branching_at_the_conversation_cap_refuses...`。

### 2.20 异步弹窗动作必须等待结果

`showModal` 的动作处理必须 `await` 异步 `onClick`；失败返回 `false` 时保持弹窗打开，
成功提示只能在 API 成功后出现。聊天设置不得在请求前提交本地状态。

*为什么*：旧实现把 Promise 当成成功并立即关闭，保存失败时用户既看不到错误、也丢失
输入；聊天设置还会在失败后继续提示“已保存”。
*钉它的测试*：`ui/tests/` 的 vitest 套件与 `ui/tests/browser/` 的对话框验收
（弹窗动作在失败时必须保持打开，且成功提示只能在 API 成功后出现）。

### 2.21 日志缓冲同时受行数与字节预算约束

每个实例的内存日志除 `log_buffer_lines` 外还必须有字节上限
（`MAX_LOG_BUFFER_BYTES`）；单行截断不能替代总字节预算。

*为什么*：`100000` 行 × `16 KiB` ≈ 1.6 GiB/实例；第三方构建的异常输出足以拖垮启动器。
*钉它的测试*：`test_reliability_features.py::test_instance_log_buffer_respects_a_byte_budget`。

### 2.22 异步页面加载必须带请求代次

> **2026-11-30 更正：这条规则此前是"文档写了、代码没做"。** 它点名了
> `createRequestGate`，但那个函数**不存在**——`grep` 全仓零命中。于是会话详情
> 加载（`ChatPage.loadConversation`）一直没有代次检查：先点 A 再点 B，A 的慢响应
> 后到就会覆盖 B 的转写（审计 M20）。这是"裁判是测试与门禁，不是文档"那条警告在
> 新功能上的重演。函数现已实现（`ui/src/lib/requestGate.ts`）并在 ChatPage 接入。

"最后响应获胜"的路径必须使用 `createRequestGate`：`begin()` 取票据 → `await`
之后用 `isCurrent(ticket)` 判定 → 目标清空/卸载时 `cancel()` 作废全部在途请求。
适用于会话详情、历史详情、Dashboard 异步订阅、参数命令预览。

*为什么*：慢响应覆盖新选择会让消息写入错误会话，或让命令预览与实际启动参数不一致。
这类缺陷只在慢后端上出现，快机器上的单元测试与浏览器测试都看不见。

*一个实现细节*：`isCurrent(0)` 必须为假。`0` 是"从未发起过请求"的哨兵；若它与
`latest` 的初值相等，一个未初始化的票据就会通过——这条断言在写
`requestGate.test.ts` 第一版时就抓到了。

*钉它的测试*：`ui/tests/requestGate.test.ts`（旧票据被拒、取消后全部作废、
`0` 永不命中）；`test_frontend_contracts.py` 断言 `ChatPage` 的详情加载在 `await`
之后**真的调用了** `isCurrent`——只扫描"文件提到 createRequestGate"是不够的，
导入一个工具而不调用它照样是死代码。

### 2.23 知识服务必须走 ProcessManager，并按阶段卸载

`knowledge_services` 启动 embedding/rerank/OCR 时必须调用现有
`ProcessManager.start_instance`，不得直接 `Popen` 一个模型服务；索引阶段先完成
OCR 提取并释放 OCR，再启动 embedding。

*为什么*：直接起进程会绕过绝对路径解析、端口预留、环境清洗、日志收口和 Job
Object；OCR 与 embedding 同时常驻还会让 8 GB 显存的设备在索引中直接失败。
*钉它的测试*：`test_knowledge_services.py` 的复用/卸载测试，
`test_knowledge_indexer.py::test_scanned_pdf_uses_ocr_once_and_caches_pages`
断言第二次强制重建不再获取 OCR。

### 2.24 知识库配额与损坏必须可见，不得静默丢数据

每个库的 2,000 文件、512 MiB 原始资料、20,000 片段上限在**写入前**拒绝；
OCR/嵌入失败只标错当前文档并保留旧索引。损坏的 `knowledge.db` 按 SQLite 恢复
流程隔离重建，不能拖死启动器。

*为什么*：知识库是用户资料资产；一次超限或半截替换会制造不可恢复的内容缺失。
*钉它的测试*：`test_knowledge_indexer.py::test_chunk_cap_errors_without_deleting_previous_chunks`、
`test_knowledge_store.py`、`test_knowledge_api.py`。

### 2.25 Chat 引用是响应契约，不是前端拼装

后端在转发前检索并把来源以 base64url JSON 写入
`X-LunarShroud-Sources`；前端解码后必须持久化到 assistant `stats.sources`，
Markdown 导出同样保留。检索失败不得回退成“无引用正常回答”。

*为什么*：前端若自己拼引用，历史重载、导出和不同客户端会各说各话；失败静默
降级则让用户误以为回答有资料支撑。
*钉它的测试*：`test_chat_api.py::test_chat_proxy_injects_knowledge_and_returns_citations`、
`test_frontend_contracts.py::test_every_custom_response_header_the_frontend_reads_is_cors_exposed`
（引用头的跨源可读性），以及 `ui/tests/browser/core-paths.spec.ts` 的引用渲染路径。

### 2.26 浏览器验收不得靠内联脚本绕过 CSP

Playwright 测试注入 axe 必须经同域路由加载脚本，不能 `addScriptTag({content})`；
后端在测试中用 `LUNARSHROUD_ALLOW_INSECURE_DEV=1` 启动，测试结束必须停止进程。

*为什么*：应用 CSP 是 `script-src 'self'`，内联注入会让“测试通过”依赖关掉真实
安全策略；后台 dev server 泄漏则会让后续端口检查假绿。
*钉它的测试*：`ui/tests/browser/core-paths.spec.ts` 与 `a11y.spec.ts`（axe 经同域
`/axe.min.js` 加载）；CI 的 “Browser core-path, accessibility and performance gate” 步骤。

### 2.27 被提升到共享容器的控件不得依赖局部委托

> **2026-11-27 重写。** 本条此前用 `workspace.js` / `observability.js` / `.page-actions` /
> `.segmented-btn` / `data-quick-launch` 举例 —— 全部随 1.0 的 `frontend/` 删除，
> `grep` 零命中，而且它断言"`core-paths.spec.ts` 只读 `.segmented-btn.active` 文本"
> 也已经不成立（那份 spec 现在用 `data-testid` + `aria-current`）。原理仍然有效，
> 所以保留的是原理与当前的落点。

**规则。** 一个控件被移到它原先所在组件的子树之外时（React 里的 portal、
`Dialog` 的 `DialogContent`、设置浮层、共享工具栏），**不能**继续依赖原组件的
事件委托或 `querySelector`：

- 委托监听器绑在旧容器的 DOM 上，节点搬走后事件不再经过它；
- 旧组件用 `ref.current.querySelectorAll(...)` 同步状态时，搬走的节点已经查不到。

控件要活着，必须**握住节点本身**：监听器绑在控件自己的元素上（React 里就是该元素的
`onClick`，因为它随节点一起移动），状态用 React state 而不是 DOM 查询。

*为什么*：1.0 实测过"卡片/列表"切换开关点下去完全无反应，而当时的浏览器测试
只断言激活项的文本 —— 于是它**因为开关是死的才一直绿**。同类还有委托顺序：
更具体的动作（行内"快速启动"）嵌在更宽的动作（"打开卡片"）里，先匹配宽的那个
就 `return`，内层按钮从未被点到。**更具体的动作必须排在前。**

*当前落点*：`SettingsSheet` 的 15 个分区、`ChatInspector` 的双视图、`ModelPickerDialog`
都是渲染在页面子树之外的浮层；它们的交互全部走组件自身的 handler，没有一处
依赖父级委托。

*钉它的测试*：`ui/tests/browser/`（`core-paths.spec.ts` 用 `data-testid` 逐个交互点，
`settings-and-params.spec.ts` 断言设置浮层内的控件真的改变状态）。
**边界诚实披露**：2.0 迁移时 1.0 的 `deep-paths.test.mjs`（"逐个点击每个非破坏性控件，
要求 DOM 变更/请求/弹窗/toast 至少发生一个"）**没有被移植**，所以"某个控件看起来在
但点了没反应"这一类缺陷仍然没有穷举门禁覆盖。要恢复它，需要在
`ui/tests/browser/` 新增逐个控件的点击套件。

### 2.28 全文检索的查询必须拆成子句，不能整句加引号

`knowledge_store.search_fts()` 不得把用户整句包成一个 FTS5 短语。
`chunks_fts` 用 `tokenize='trigram'`，整句短语等价于“必须存在逐字相同的子串”，
对自然语言问句几乎永远为空——混合检索会**静默退化成纯向量**。
中文问句必须拆成 CJK 连续段再取 3-gram 子句用 `OR` 组合（trigram 至少 3 字）。

*为什么*：实测量化过——在 377 片段法律法规库、17 道标注题上，整句加引号时
`hybrid` 与 `dense` 的排序**一模一样**（17 题中lexical 分支命中 0 次，
hit@1 35%、MRR 0.432）。拆成子句后：hybrid hit@1 **52%**、MRR **0.634**；
hybrid+rerank hit@1 **76%**、hit@3 **94%**、MRR **0.843**。
已有的 `test_fts_search_handles_chinese_and_escapes` 只测了“密码法”这种三字
精确短语，所以它**恰好测的是退化路径也能过的特例**，什么都没钉住。
*钉它的测试*：`backend/tests/test_knowledge_store.py::
test_fts_search_matches_a_paraphrased_question`（改回整句加引号必红）。

### 2.29 用户点名给进来的缺失路径必须报错，不得静默跳过

`knowledge_extract.collect_paths()` 对**用户显式列出**的不存在路径必须抛
`ValueError`；只有目录遍历中消失的文件、符号链接与 reparse point 才继续跳过。

*为什么*：“添加资料”成功提示是按这条调用的成功来发的；静默跳过会让界面显示
已添加，而那份资料其实从未入库，用户不会再去查。这是 §2.24 的同一条不变量在
“选择”而不是“配额”上的形式。
*钉它的测试*：`test_knowledge_extract.py::
test_collect_paths_refuses_a_named_path_that_does_not_exist`（后端）；
前端那半（要求 400 + 本地化 toast + 弹窗保持打开且输入不丢）**当前无门禁** ——
1.0 的 `adversarial.test.mjs` 未随 2.0 迁移。

### 2.30 知识服务必须用 lease()，且复用不得夺走回收权

两条相关约束：

1. 索引阶段取嵌入服务必须走 `knowledge_services.lease(...)`（上下文管理器），
   不能用裸 `acquire()`。
2. `_reuse_running()` 返回的句柄，**只要那台实例的名字带 `[KB] ` 前缀就必须仍然
   `owned=True`**。

*为什么*：`release()` 对 `owned=False` 的句柄直接返回。曾经的行为是：索引一旦
复用了一台正在跑的 `[KB]` 实例，那台实例就永久躲过空闲卸载 —— 实测有一个嵌入
服务在文档承诺的 10 分钟之后仍然常驻 **22 分钟以上、约 2 GB 显存**。同时索引
阶段用的是裸 `acquire()`，没有任何人负责释放，而 reaper 只在 `lease()` 里启动，
所以"跑完一次索引"本身就等于"服务常驻"。这条不变量是 8 GB 单卡能反复索引的前提。
*钉它的测试*：`test_knowledge_services.py::
test_a_reused_knowledge_service_is_still_reaped`、
`test_knowledge_indexer.py::test_indexing_releases_the_embedding_lease`

### 2.31 前端读取的每个自定义响应头都必须进 CORS expose 清单

打包态页面源是 `tauri.localhost`，对后端 API（`http://127.0.0.1:<port>`）是
**跨源** fetch：浏览器只允许 JS 读 CORS 安全列表头 +
`Access-Control-Expose-Headers` 清单里的头。`main.py` 的 expose 清单必须覆盖
前端 `headers.get('X-LunarShroud-*')` 实际读取的**全部**头；前端新增读取任何
自定义响应头时，必须同步把它加进清单。

*为什么*：2026-10-25 独立审计实测——清单只含 `X-LunarShroud-Dropped-Turns`
时，知识库引用（`X-LunarShroud-Sources`）与未命中提示（`X-LunarShroud-Knowledge`）
在**安装版**里永远读到 `null`：引用不显示、不落库、导出缺 Sources 段、未命中
不提示，而后端其实把资料注入了模型（回答里带着 `[1][2]` 编号）。源码运行通道
（同源）与 TestClient（无 CORS 过滤）都测不出这条断裂——三道现有门禁全是同源的。
*钉它的测试*：`test_auth_coverage.py::
test_cross_origin_responses_expose_every_chat_contract_header`（带真实 Origin
走完整中间件链）、`test_frontend_contracts.py::
test_every_custom_response_header_the_frontend_reads_is_cors_exposed`
（从前端源码反向扫描读点、与真实中间件配置对账，防止清单与前端再脱节）。

### 2.32 知识服务的回收与租约必须按服务键互斥

`knowledge_services` 的 `acquire`/`lease`/`release` 对**同一个服务键**的
操作必须经 `_key_lock_for(key)` 串行化：`lease` 在键锁内完成"acquire + 标记
`_ACTIVE`"；`release` 在键锁内复核 `_ACTIVE` 并把实例加入 `_RETIRED` 后才能
stop；`_reuse_running` 不得收编 `_RETIRED` 里的实例；`release_kind` 的忙判定
按具体键、不按整个类别。

*为什么*：`release_idle` 在锁内选候选、在锁外 stop，两步之间的窗口里一次新的
acquire 会拿到"马上就要被停掉"的句柄，那次检索以 502 收场——可自愈但无法追查。
锁序恒为 key_lock → `_LOCK`（键锁用 RLock，`lease` 重入 `acquire`），不得倒置。
*钉它的测试*：`test_knowledge_services.py::
test_release_cannot_stop_a_service_that_was_just_acquired`（stop 钩子确定性
复现交错）、`::test_release_kind_only_skips_the_busy_key_not_the_whole_kind`、
`::test_idle_unload_skips_busy_services`。
（把两处改动分别退回去，对应测试必红）。

### 2.33 计算设备的传递通道按后端而定，且必须钉在真实包上

CPU / Vulkan / OpenVINO / ROCm 四个官方 Windows 包 `--version` 完全相同、
`--help` 的 GPU flag 集合也逐字相同（实测 b11929）——**版本串与 help 无法区分
后端**。识别只能靠同级加速 DLL（`ggml-openvino.dll` / `ggml-hip.dll` /
`ggml-vulkan.dll`）与构建自己的 `--list-devices`。

- 设备名的解析正则必须要求**以数字结尾**，否则 `error: something broke` 这类
  报错行会被当成名为 `error` 的设备（写完即被测试抓出过）。
- OpenVINO 后端**不认 `--device`**（实测传了直接退出：`... chosen with the
  GGML_OPENVINO_DEVICE environment variable, not -dev`）。设备必须译成
  `GGML_OPENVINO_DEVICE` 环境变量（`OPENVINO1` → `GPU.0`，取自
  `--list-devices` 描述里的 `GGML_OPENVINO_DEVICE=` 前缀，并剥掉
  ` (selected)` 标记）；翻译不出来或多设备时必须 400 拒绝启动，不得猜。
- ROCm 构建在没有受支持 AMD 独显时会**静默退回 CPU**并正常就绪（实测
  ~6.8 tok/s，比 Vulkan GPU 慢一个数量级）；实例就绪时必须给出
  `warnings` 提示（不是 `error_message`——后者在 RUNNING 态被渲染成红色错误）。
- 相关测试不得写死机器路径：`study/` 里有真实包就对它们断言，没有就 skip
  （`test_multibackend_runtimes.py`）。

*钉它的测试*：`test_device_backends.py`（设备翻译/`(selected)`/argv 通道/
DLL 判别）、`test_multibackend_runtimes.py`（四包归属与设备枚举）、
`test_runtime_path_sync.py`（路径双向同步）。

### 2.34 文档、配置与工作流必须与"产品实际提供的东西"一致

**任何一份会公开的文档里提到的路径/命令/产物，都必须是这个仓库真的有的东西。**
指一个被刻意排除的文件、跑一个没发布的脚本、要求一个已移除的产物，都是缺陷——
读者会照做，然后撞墙，而所有测试仍然全绿。

已实际踩过的四类（2026-11-05 一轮审计全部命中）：

1. **文档指向被排除的文件**：`CHANGELOG.md` 曾让读者去看两份内部状态/风险文档；
   `docs/KNOWLEDGE_BASE.md` 曾让读者直接执行一个检索评测脚本；`FRONTEND_CONTRACT.md`
   曾让贡献者跑本机预览工具。这些都指向 `CURATED_EXCLUDES` 里的条目，公开树里
   不存在。
2. **注释指向被排除的文档**：`backend/api/*.py` 的模块文档字符串曾写"见
   `<内部规划文档>` §P1"。源码也是公开的，注释同样是给读者看的。
3. **文档与工作流互相矛盾**：README 说"本版不提供 NSIS 安装包"，而
   `release.yml` 硬性要求"恰好 1 个安装包"否则 `throw` —— 按文档打 tag 发布会
   直接失败。反过来也一样危险：配置留着但没人验收。
4. **`.gitignore` 漏了产物目录**：`.zip` 规则只覆盖归档本身，`release/` 目录
   （部署器把 launcher + backend 放这里）与 `release/dist/SHA256SUMS.txt` 不被
   任何规则命中。一次本地打包就会把 40 MB 产物留在工作树里，发布镜像门禁会把它
   当成"该发布的文件"。**审计 `.gitignore` 的正确方法是问"构建会写出哪些目录"，
   而不是问"哪些扩展名要忽略"。**

*为什么*：这类错误不会让任何测试变红——它们是"文档说 A、代码做 B"的静默漂移。
公开仓库的价值全在"clone 下来能直接用/能照文档做"，一份指错路的文档让整条
通道失效，而维护者看到的是全绿的 CI。

*怎么防*：改动文档/配置/工作流时，逐个把它们提到的路径与产物在当前工作树里
`ls` 一遍；`.github/workflows/*.yml`、`.gitignore`、`docs/*.md`、根 README 属于
"必须与实际一致"的清单。移除一个产品能力（通道、脚本、产物）时，必须在**同一次
改动**里清掉：工作流步骤、bundle/构建配置、测试断言（反转成"不得再出现"）、
README 的中英两份、`docs/RELEASE.md`/`BUILDING.md`/`GETTING_STARTED.md`、
以及本节 §4 的产品边界条目。

*钉它的测试*：
`test_release_mirror_gate.py::test_release_workflow_publishes_the_portable_zip_and_no_installer`
（双向断言 + 配置层校验）、
`test_packaging_contracts.py::test_build_rs_does_not_stage_a_bundle_resource_copy`。

### 2.35 CI 是"开发机进不去的状态"的唯一环境，必须本地构造

2026-11-05 追一条 CI 红点花了六轮。事后看，每一次"本地全绿"都不是因为代码
正确，而是因为**开发机的状态恰好避开了那个缺陷**：

| 缺陷 | 开发机为什么看不到 |
|---|---|
| 3 个 GPU 用例依赖宿主机 `nvidia-smi` | 本机装了 N 卡驱动 |
| `.mjs` 被当 `text/plain`（MIME 来自 Windows 注册表） | 本机注册表有 `.mjs` 映射 |
| a11y 测到 `page-fade-in` 中途的混合色 | 本机快，页面早已稳定 |
| `.hardware-chip.is-empty` 用 `opacity: 0.55` | 本机有 N 卡，不走空态分支 |
| 浅色主题对比度 | 本机主题是 dark；headless 默认报 light |

**规则：凡是"只在 CI 红"的现象，第一个问题不是"哪行代码错了"，而是
"CI 有哪些状态我的机器永远进不去"。** 列出这些状态（无 GPU / 浅色 /
干净数据库 / 无注册表项 / 慢机器），然后在本地**强行构造**它们：

```js
// 强制一个开发机不可达的 UI 分支
await page.evaluate(() => {
  document.body.className = 'theme-light';
  document.querySelectorAll('.hardware-chip').forEach((c) => c.classList.add('is-empty'));
});
```

配套的两条硬要求：

1. **门禁失败时必须自带证据**。只打印 `color-contrast: 2 node(s)` 等于没有信息；
   `gotoApp()` 失败要 dump HTTP 状态、DOM 快照、全部 console 错误与失败请求，
   axe 断言要带**选择器 + HTML + 前景/背景色 + 实测比值**。本轮正是靠
   `4.42 / #6d6d76 / #eeeef1` 一行点破根因的。
2. **"变绿"不能单独作为"修好"的证据**。修完后必须**注入一个真缺陷**，
   证明门禁仍会红（本轮注入 `--color-text-tertiary: #C8C8D0` → 报 17 个并失败）。
   只验变绿分不清"修好了"和"把断言放宽了"。

**判据**：违规**数量**在多次运行间变化（实测 0/2/4/5），说明测到了中间态（竞态）；
固定缺陷的数量是稳定的。

*为什么*：这类缺陷全部是真实产品问题（无显卡用户的白屏、读不清的芯片、
深色机器上看不到的浅色主题缺陷），不是"CI 太挑剔"。在本地构造状态比等 CI
快一个数量级，而且能拿到可复现的证据。

*钉它的测试*：`test_ui_tokens.py::test_is_empty_states_never_dim_with_opacity`、
`::test_empty_chip_colors_meet_wcag_aa_in_both_themes`；
`ui/tests/visual/acceptance.mjs`（门禁前的自检矩阵，含四种强制状态）。

### 2.36 前端颜色只能来自令牌，且主题相关的角色不能用 Tailwind 任意值

**规则。** 所有颜色字面量只能出现在 `ui/src/styles/tokens.css`；组件里必须用
`var(--token)`。会随主题变化的角色（`--primary-fill` / `--on-primary` /
`--danger-fill` / `--on-danger`）必须走 `app.css` 里的普通类
（`.fill-primary` / `.fill-danger` / `.fill-success`），**不能**写成
`bg-[var(--primary-fill)]`。

另两条同源禁令：

- `text-[var(--text-sm)]` 在 Tailwind 4 里编译成 **`color: var(--text-sm)`** ——
  一个无效颜色，元素回退到继承色。必须写 `text-[length:var(--text-sm)]`。
- 禁用态**不得**用 `opacity` 调暗整个控件：标签会跟着变淡。

*为什么*：`@theme inline` 在**构建时**把令牌值代进去，所以
`bg-[var(--primary-fill)]` 一旦写死就再也跟不上 `.theme-dark` 的覆盖；实测结果是
深色主题里出现白底白字（1.01:1）。`text-[var(--text-sm)]` 那条更隐蔽：**183 处**
调用点全部静默丢失字号，单元测试全绿，只有 axe 抓到。`disabled:opacity-45` 把禁用
主按钮的标签压到 3.1:1——禁用控件仍然需要被读懂（"我为什么点不动"）。

*钉它的测试*：`test_ui_tokens.py`（195 条：无颜色字面量、无调色板工具类、任意值必须
声明类型、主题角色只能走类、双主题 AA、代码面板对 `--code-bg` 的对比度）；
`ui/tests/browser/a11y.spec.ts`（axe 双主题）。

### 2.37 Agent 工具的四条硬边界

**规则。** ①任何工具路径必须先 `Path.resolve()` 再与授权根比较，绝对路径 / UNC /
盘符相对路径 / `..` 逃逸一律拒绝；②`run_command` **永不**带 shell（`shell=False`
+ argv 列表），且子进程环境必须经 `sanitized_child_env()`；③待批准的调用时循环必须
**挂起**——既不执行也不丢弃，超时按拒绝处理；④**`argv[0]` 的裸名不得交给
`CreateProcess` 直接解析**，必须先用 `which_on_path` 解析成绝对路径，解析不出来就拒绝。

**③ 的适用范围（2026-11-27 修订）。** "要不要批准"不再是常量：`request` 档每次
都问、`delegate` 只问高风险调用、`auto`/`full` 不问（见 §4 的四档与
`backend/core/tool_permissions.py`）。**但这条不变量的实质没有被放宽** —— 它要求的是
"需要批准时，循环必须挂起而不是跳过、不是超时放行"。`test_tool_permissions.py`
的 `TestGuardsAreNotPartOfTheDial` 钉住另外三条与档位无关；审批门的挂起语义由
`test_agent_tools.py` 的批准门用例钉住。

**①的适用范围。** 路径必须落在授权根内这一点，只有 `full` 档解除。UNC 在**任何**
档位都被拒绝，因为那属于出站连接而不是"本机哪个位置"。

*为什么*：这套能力的边界只能由代码保证，不能靠模型的判断。字符串前缀比较会被一条
`link -> C:\Users` 绕过；带 shell 的 argv 会让 `&&` 和反引号变成程序；而"跳过未决
审批"等于让模型执行用户没看过的东西——这正是审批门存在的理由。

*第四条是 2026-11-23 安全审计实测出来的，不是推测*：Windows 的 `CreateProcess`
按**调用进程自己的当前目录**优先搜索裸名——**不是**子进程的 `cwd=`。实测在启动器
cwd 放一个 `agentprobe.exe`，然后 `run_command(["agentprobe", ...])` 就直接执行了
它。用户批准一条看起来无害的命令，实际跑的是别人种下的二进制。这条与 §2.1 是同一
类缺陷，只是出现在新路径上。

*一个测试陷阱*：Windows 上 `subprocess.run(shell=True)` 对**列表** argv 会正确加
引号，所以"命令能跑通且退出码不变"这类断言在有无 shell 时结果相同，**测不出
shell**；同理"裸名能跑通"也测不出 §2.37④（父母的 cwd 里恰好没有同名文件时全绿）。
这类不变量只能钉在行为上：shell 用 spy 断言 `shell is False`，裸名劫持**在启动器
cwd 里真的种一个 exe**再断言请求被拒。

*钉它的测试*：`test_agent_tools.py`（42 条：批准门、拒绝回灌、逃逸拒绝、无 shell、
环境清洗、裸名劫持拒绝、重复调用上限、取消不报 done、每条声明都真的可执行）；
注入缺陷验证：关掉批准分支 → 4 条红；`shell=True` → 调用点断言红；退回裸名解析 →
劫持测试红。

### 2.38 外部引擎是"用户已经在跑的服务"，不是启动器的子进程

**规则。** `engine_registry` 只记录 `{kind, label, base_url, model, api_key_env}`；
**永不**安装、升级或 spawn 一个外部引擎。默认只接受回环地址
（`LUNARSHROUD_ALLOW_REMOTE_ENGINES=1` 才放开）；`api_key_env` 必须是**环境变量名**，
不是密钥本身。`openai_compat` 引擎**没有** `/tokenize`，因此它的 token 数必须标注为
估算，不得输出精确外观的数字。

*为什么*：vLLM 官方文档明确写 "does not support Windows natively"，SGLang 同理；
"一键安装"需要多 GB 下载、WSL 发行版与匹配驱动，失败信息用户无法行动，并且直接
破坏离线承诺。而一个精确外观的 token 数会让上下文裁剪看起来有依据，实际是字符数
猜测——用户会毫无解释地丢掉长对话的尾部。

*钉它的测试*：`test_engines.py`（35 条：回环策略、未知 kind 不默认、密钥名校验、
注册表损坏容错、探测历史保留、CJK 估算、`usage_estimated` 标记，以及 2026-11-23
审计新增的 URL/凭据/响应预算用例）；
`backend/tests/manual_engine_e2e.py`（9/9，对着真实 HTTP 的假 OpenAI 服务）。

### 2.39 "不可能成功"的外部输入必须在边界处变成可读的错误，不能变成 500 或进程退出

**规则。** 四条，各自对应一个已实测的失败形态：

1. **`base_url` 必须用 `httpx.URL` 解析**，不能用 `urlparse`。`urlparse` 是字符串
   切分器：它接受 `http://127.0.0.1:abc`，而 `httpx.InvalidURL` **不是**
   `HTTPError`，于是 probe 的 `except httpx.HTTPError` 接不住，端点回 500。
   同时拒绝 userinfo（`http://user:pw@…` 会被持久化进 `engines.json` 并作为
   Basic auth 发出）、query/fragment（我们追加 `/v1/models`，query 会改变实际
   请求）、端口越界、路径空白。
2. **`probe()` 捕获 `Exception`**，不是 `HTTPError`。它是个**诊断**工具：它的职责
   就是说出哪里不对。非 ASCII 的 `api_key_env` 会在构造 header 时抛
   `UnicodeEncodeError`，那也是 probe 该报告的事实。
3. **`uvicorn.Server.serve()` 在绑定失败时调 `sys.exit(3)`。** `SystemExit` 是
   `BaseException`，`except Exception` 接不住 —— 一个本地进程占住
   `api_server_port` 就能让**整个后端退出**（启动期与 `POST /api/api-server/restart`
   各实测一次）。网关必须**自己预绑定 socket**，把失败变成 `manager.error`。
4. **注册表/引擎响应必须有字节预算**，不只是条数预算。`/v1/models` 的响应会被
   写进 `engines.json` 并由每次 `GET /api/engines` 回传；200 个 1 MiB 的 id 就是
   200 MB 的注册表。

*为什么*：这四条的共同点是"输入本身就不可能成功"，而失败被表达成了
"服务端出错了"或"进程消失了"。用户看到的 500 让他们以为启动器坏了；退出的后端
则根本没有界面可以报错。

*钉它的测试*：`test_engines.py` 的 `test_urls_httpx_rejects_are_refused_at_validation`、
`test_credentials_in_the_url_are_refused`、`test_api_key_env_cannot_name_an_internal_variable`、
`test_an_unhashable_kind_is_a_400_not_a_500`、`test_probe_reports_a_broken_url_instead_of_raising`、
`test_probe_refuses_an_unreasonably_large_model_list`、`test_a_deeply_nested_registry_reads_as_empty`；
`test_api_server_gateway.py` 的 `test_a_busy_port_is_reported_instead_of_killing_the_process`、
`test_the_gateway_refuses_an_oversized_body`、`test_the_request_log_bounds_attacker_controlled_fields`。

### 2.40 密钥字段在**每一条**响应上都要脱敏，且"清除"必须有独立路由

**规则。** `api_server_key` 在 GET、PUT、以及任何返回整份配置的路径上都必须被
替换成空串；空串在写入方向上表示**保持不变**，绝不表示删除。清除密钥只能走
`DELETE /api/api-server/key`。

*为什么*：2026-11-03 只修了 GET 的脱敏，2026-11-23 的引擎审计发现
`PUT /api/system/config` 直接把 `update_config()` 的返回值回显，同一个密钥从另一
条路径又进了 WebView。而同一次修复里，我写的注释推荐了一条**并不存在**的路由
（§2.34 的原样重演）——这说明"只改一半"是这个仓库里最容易复发的一类缺陷。

*钉它的测试*：`test_regressions.py::test_putting_the_settings_form_back_does_not_clear_the_gateway_key`
（同时断言 PUT 不回显）、`test_the_system_config_endpoint_never_returns_the_gateway_key`。

### 2.41 TS 类型是**断言**，不是校验 —— 每个手写类型都要有对账测试

**规则。** `apiGet<T>` 不做运行时校验（`request()` 最后是 `return payload as T`），
所以一个写错的 TS 接口会让整条链路一路活到渲染时。任何**手写的**后端响应类型
（`types.ts` 里的 `interface`/`type`）都必须有一条 pytest 把它的字段与路由源码对账，
方向是双向的：后端多一个字段、前端多一个字段，都要红。

**已实测的三种形态**（全部在 2.0.0 上真实发生）：

| 形态 | 例子 | 后果 |
|---|---|---|
| 信封当裸值 | `/api/chats` 返回 `{conversations:[…]}`，类型写成 `Conversation[]` | 侧栏永远"没有会话" |
| 对象当数组 | `/api/system/storage` 的 `databases` 是 `Record<label, …>`，类型写成 `Array<{name,…}>` | 点开设置→开发者 **整个窗口崩成白屏** |
| 字段名臆造 | `SystemPaths` 写 `python`/`log_dir`/`launcher_port`，路由发的是 `python_version`/`logs_dir`/`listening_port` | 页面不报错，只是那些行永远空白 |

第三种最危险：前两种会抛，第三种安静地显示空值，没有任何信号。

*为什么不能靠 typecheck 兜住*：`npm run build` 里确实有 `tsc --noEmit`，但它校验
的是"代码与**类型**一致"。类型本身就是谎的时候，编译器无法反对——它只知道 `.map`
在 `Array` 上存在。所以这类缺陷只能在**边界**上对账（源码 ↔ 类型），或者用真实
浏览器跑一遍那条路径。

*钉它的测试*：`test_frontend_contracts.py::test_the_conversation_list_call_matches_the_response_envelope`、
`::test_the_storage_report_matches_the_ui_type`、
`::test_the_system_paths_type_names_the_fields_the_route_returns`；
浏览器侧 `ui/tests/browser/settings-and-params.spec.ts` 的第一条（点开开发者页，
断言不出现 `[data-testid="app-crash"]`）。

### 2.42 源码用到的每个 i18n key 必须存在于字典里

**规则。** `translate('x')` 的静态 key、以及由路由 id 拼出来的 `nav.*`，都必须
在合并后的字典（`zh-CN.ts` + `en-US.ts` + `extra.ts`）里存在。

*为什么*：现有的奇偶性测试只比对**中英两边键集合相同**，所以一个**两边都没有**的
key 能安然通过，然后在界面上原样显示成 `nav.params`。2.0.0 就这样发布了：路由 id
是 `params`，字典里只有 1.0 遗留的 `nav.param_editor`，于是工具栏标题、页面副标题、
模型字段标签全是原始 key。新门禁一上线就抓出 **19 个**（排除 2 个正则误捕后 17 个）。

*一个测试陷阱*：正则扫源码会把注释里的 `translate('constructor')` 和动态拼接的
`translate('app.theme.' + x)` 也扫进来。前者要显式排除，后者按"前缀"跳过——动态
key 由 `nav.${route}` 那条单独覆盖。

*钉它的测试*：`ui/tests/i18n.test.ts` 的
`every static translate() key exists in the dictionaries` 与
`every route id has a nav.* translation`。

### 2.43 参数界面的"短描述"与"长说明"必须分开，控件类型必须按后端词汇渲染

**规则。** ①`ParamMeta` 同时有 `summary`（一行，≤60 字）与 `help`（完整说明），
前者直接显示、后者默认折叠；`summary` 留空时由 `_derive_summary()` 从 `help` 首句
确定性兜底。②控件分支必须认后端实际发出的 `type`（`switch`/`float`/`password`/
`multi`），不能自己发明词汇。③分组用**单页可折叠区段**，初始展开状态读后端的
`default_open`；④`depends_on*` 必须用于过滤，不能用"全都显示"。

*为什么*：92 个参数每个都挂一段完整说明，就是一面文字墙——用户的原话是
"描述内容直接暴露展示，界面臃肿浮夸"，而 8 个分组 tab 让"看全所有参数"需要点 8 次。
更严重的是②：前端判断的是 `'boolean'` 而后端发 `'switch'`，于是 **14 个开关全部
渲染成文本框**（里面写着 `"true"`），7 个 `float` 落进文本分支，而唯一的
`password` 参数（`api_key`）**明文显示**。

后端的 `default_open` 与 39 条 `depends_on*` 从 1.0 就存在，`ParamGroup` 的注释
甚至写着"用于前端折叠面板渲染"——设计意图有，实现没落。

*钉它的测试*：`test_reliability_features.py::test_every_parameter_has_a_short_summary_and_a_long_help`
（非空、≤60、不与 help 重复、兜底函数本身）；
`ui/tests/browser/settings-and-params.spec.ts` 的第三条（8 个区段同时在 DOM、
默认只展开 3 个、说明默认折叠、搜索生效）。

### 2.44 颜色令牌不得放进字号槽位

**规则。** `text-[length:var(--text-tertiary)]` 是错的：`--text-tertiary` 是**颜色**，
放进 `font-size` 后声明无效、被浏览器丢弃，元素静默继承正文字号。要写
`text-[length:var(--text-xs)] text-[var(--text-tertiary)]`——字号与颜色各写各的。

*为什么*：这是 §2.36 的镜像缺陷（那条钉的是"字号令牌当颜色"）。实测有 **96 处**，
包括参数页每一个说明段落。它们以**正文大小、正文对比度**渲染，所以"说明文字"
看起来和控件正文一样重——这正是"界面臃肿"的观感来源之一。

修的时候要当心：把失效声明改成生效声明，会**暴露**原本被掩盖的对比度不足。
本轮修完 96 处后 axe 立刻在深/浅两个主题上报出两处 `--text-quaternary` 不够
AA（侧栏搜索框 placeholder、composer 下方提示行），一并降级到 `--text-tertiary`。

*钉它的测试*：`test_ui_tokens.py::test_colour_tokens_are_never_used_as_a_font_size`；
`ui/tests/browser/a11y.spec.ts`（axe 双主题）是第二道网。

### 2.45 路径字段必须有原生选择器，且只有一处 IPC 封装

**规则。** 任何让用户填绝对路径的字段（可执行文件、模型目录、授权目录、嵌入模型）
都用 `PathInput`（`ui/src/components/ui/Input.tsx`），它内部调 `pickPath()`
（`ui/src/lib/api/client.ts`）。**不得**再手写 `window.__TAURI__` cast。
取消（`null`）必须**保持字段不变**——把"取消"当成"清空"，或在取消时弹
`window.prompt`，都是把用户的操作理解反了。

*为什么*：Tauri 侧 `open_file_dialog`/`open_directory_dialog` 一直都在，但前端只有
两处各自手写了一遍 cast，其余 8 个路径字段是纯文本框——设置里最关键的那个
"llama-server.exe 路径"只能靠手打。1.0 有过这功能，2.0 移植时丢了（字典里
`params.browse`、`knowledge.browse`、`params.dialogFailed` 至今留着，但无人引用，
这就是痕迹）。

*钉它的测试*：`ui/tests/browser/settings-and-params.spec.ts` 的第二条（两处路径行
都有"浏览…"按钮）。**边界诚实披露**：Tauri 原生弹窗无法在 Playwright 里驱动，
"真的弹出资源管理器"只能在打包态手工点一次；自动测试钉的是"控件存在且接了
正确的字段"。

### 2.46 前端类型**不得**留索引签名，且每个响应形状都要对账

**规则。** `types.ts` 里任何镜像后端响应的 `interface` **不得**写
`[key: string]: unknown`；字段集合必须与路由/`DEFAULT_CONFIG` 双向一致，并由
pytest 双向断言。

*为什么*：2.0.0 发布了"设置里保存默认模型目录必失败"。根因是前端发
`model_directory`、后端只认 `default_model_dir`，而 `update_config` 对未知键
直接 400 —— 一个错名让整个"常规"页永远无法保存。它之所以能通过所有门禁，正是
因为 `AppConfig` 上那行索引签名让 `tsc` 没有立场反对，而 `apiGet<T>` 只做
`return payload as T`。同一轮还发现两个从未报错的同类：`SystemOverview` 写
`memory_used_mb` 而路由发 `memory_used_gb`（状态栏 RAM 恒为"—"）、`GpuInfo`
写 `utilization_percent/temperature_c` 而路由发 `utilization/temperature`
（监控表两列恒为"—"）。这类缺陷的共同点是**界面只是空着，没有任何错误**。

*钉它的测试*：`test_frontend_contracts.py` 的
`test_the_app_config_type_matches_the_backend_config_keys`（双向）、
`test_every_key_the_settings_sheet_writes_exists_in_the_backend`（扫设置页源码里
实际写入的键）、`test_the_system_overview_type_matches_the_route_it_reads`。
**门禁扫不到东西必须红**：设置页从 `setDraft` 改成 `patch()` 后匹配数归零，
该测试报的是"could not find any settings-field writes"而不是空过。

### 2.47 数据目录：显式意图才算数，且指针文件不可信

**规则。** 冻结态的 `DATA_DIR` 解析顺序是
`LUNARSHROUD_DATA_DIR` → `<exe>/data-location.txt` → `<exe>/portable.txt`
→ `%APPDATA%` → `%LOCALAPPDATA%` → 用户目录 → exe → TEMP，**每个候选都必须
实测可写**才生效。三条额外约束：

1. 便携判定**只认显式标记 `portable.txt`**，不得用"`<app>/data` 恰好存在"。
2. `data-location.txt` 只接受**绝对路径**，且同样要过写探测——它躺在用户可写的
   exe 旁边，照单全收等于让一个被种下的文件把数据库与密钥重定向到任意目录。
3. 迁移是 **copy + 指针**：源目录保留、逐文件校验、SQLite 走 backup API（避开
   WAL 半截）、有实例在跑时拒绝、指针文件最后原子写入。删指针即回滚。

Rust 外壳的 `data_dir_candidates` 必须逐条复刻同一顺序，否则外壳读的是另一个
`config.json`，端口/托盘设置会与后端分叉。

*为什么*：便携包没有安装器，数据跟着解压目录走是用户能理解的承诺；而"目录
恰好存在"不是意图的证据——源码树永远有 `<repo>/data`，用存在性判定会让开发机
的 data 被当成便携目录（实测让 `test_frozen_data_dir_*` 变红）。

*钉它的测试*：`test_data_migration.py`（四个解析分支、目标已存在、相对路径、
目标在源内、不可写、WAL 内容、损坏库按字节复制、有实例时 409）、
`test_regressions.py::test_frozen_data_dir_falls_back_when_appdata_is_unwritable`。

### 2.48 联网搜索：默认开启、内置服务商、逐次批准；代理只对**回环**禁用

> **2026-11-30 重写。** 旧规则是"默认关闭 + 端点必须由用户提供 + 只接受回环地址"。
> 用户否决了它：*"联网搜索后台开关应该始终保持开启状态，在应用内是否启用由用户
> 决定…那你搞出来干嘛…记住，数据保存在本地，不意味着不能从外界获取信息！"*
> 旧规则的实际效果是发布了一个只能靠自建 SearXNG 才能打开的headline 能力。

**规则。** 三条：

1. **默认可用。** `web_search_enabled` 默认 `True`，`web_search_provider` 默认
   `wikipedia`（免密钥、无端点）。产品内置服务商目录
   （`backend/core/web_search_providers.py`：`wikipedia` / `duckduckgo` / `searxng` /
   `tavily` / `custom`），用户只决定**在应用内是否启用**，不再需要先搭服务。
   免密钥服务商必须真的能出结果——"开箱可用"是验收项，不是文案。
2. **每一次调用单独批准。** 批准条显示查询词；`disabled_auto_approve_tools` 对
   联网工具意味着"连会话内免批准都不给"。四档权限**不改变**这一条
   （§2.54 的例外名单）。
3. **代理语义按流量方向分，不按模块分。** 回环流量（用户自填的 SearXNG / custom
   端点）必须 `trust_env=False`（§2.10）；**远端公网流量必须允许系统代理**——
   只强制前者会把"浏览器能上网、搜索超时"变成常态。两者都 `follow_redirects=False`。

*为什么*：搜索是产品能力，把它的默认值设成"关闭"等于没做。而 `trust_env=False`
被当成"所有网络请求的纪律"是 §2.10 的误读——那条讲的是本地健康探测，不是出站。
2026-11-30 实测：本机只能经 `https_proxy=127.0.0.1:7890` 出网，强制绕过代理后
Wikipedia 在 TLS 握手超时，而同一台机器的 `curl` 走代理返回 200。

*又一个真实教训*：Wikimedia 对**没有 User-Agent** 的请求直接 403
（`Please set a user-agent`）。所以远端服务商必须带一个可联系的标识
（`USER_AGENT`，含项目 URL），不能冒充浏览器——冒充 UA 正是这类策略要惩罚的行为。

*钉它的测试*：`test_web_search.py` 的
`test_search_is_usable_out_of_the_box_with_a_keyless_provider`（默认 provider 免密钥
免端点）、`test_remote_providers_honour_the_system_proxy_while_loopback_endpoints_do_not`
（**双向**：远端不得 `trust_env=False`、用户端点必须 `trust_env=False`，并断言 UA
存在）、`test_the_provider_user_agent_is_a_contactable_identifier`、
`test_a_keyless_provider_without_a_user_agent_is_refused_upstream`、关闭态拒绝、
不跟随重定向、超大响应拒绝、非 http(s) 结果被丢弃、声明只在开启时出现、
`test_the_frontend_provider_list_matches_the_backend_closed_set`（设置页与服务商闭集
双向对账）；`test_offline_contract.py` 钉默认值，`test_tools_catalog.py` 钉
"默认即可用"。代理语义的红-绿已实测：把远端客户端改回 `trust_env=False`，
该用例报 `assert False is not False`。

### 2.49 客户端方法必须有调用点，或有一条写下来的理由

**规则。** `ui/src/lib/api/index.ts` 里每个 `XxxApi.method` 要么在 `ui/src` 内有
调用点，要么进 `test_frontend_contracts.py` 的 `INTENTIONALLY_UNWIRED` 冻结名单
并写明理由。两个方向都断言：未列出且无调用 → 红；已列出但现在有调用 → 也红
（否则名单会烂成一份借口清单）。

*为什么*：2026-11-26 清查时 **21 个**客户端方法零调用，而对应的后端路由、测试、
双语文案全都完整——模型默认值、参数配方、失败诊断、复制启动命令、清空全部会话、
数据目录回滚、提示词编辑、项目改名/删除、定时任务编辑。这些在每个"止步于 API 边界"
的测试里都不可见，却一直在被维护。这就是一个仓库变成"没人能用的功能博物馆"的
具体机制。

*同一批里还有四条**两侧同时漂移**的契约*，形态各不相同，但都表现为
"HTTP 200 + 结构良好的响应 + 空白界面"：

| 形态 | 后端真值 | 前端声明 | 后果 |
|---|---|---|---|
| 裸数组 vs 信封 | `GET /api/history` 返回 `list[dict]` | `{records: HistoryRecord[]}` | 历史页永远"无记录" |
| 帧缺判别字段 | 日志帧无 `type` | 按 `type === 'logs'` 硬门过滤 | 日志页永远空 |
| 扁平字典 vs 列表 | recipes 返回扁平对象 | `{recipes: ApiServerRecipe[]}` | 接入片段整块不渲染 |
| 字段名臆造 | `bytes` / `valid` / `include_logs` | `size` / `verified` / `includes_logs` | 备份大小恒为 `—` |

外加一条**能力通路整体断开**：`streamTurn` 从 `message.content` 建历史、硬传
`attachments: []`，注释写着"图片已经在用户消息里"——图片在数据库里，不在请求里，
于是视觉对话端到端从未工作过。

*钉它的测试*：`test_every_client_method_has_a_caller_or_a_written_reason`、
`test_the_history_list_call_matches_the_bare_array_route`、
`test_every_instance_log_frame_carries_its_type`、
`test_the_api_server_recipes_call_matches_the_route`、
`test_the_backup_entry_type_matches_user_backup_rows`、
`test_the_chat_send_path_carries_message_attachments_to_the_model`、
`ui/tests/browser/wave1-truth.spec.ts`（真后端 + 真实例，读存储状态与原始帧）。

*一个测试陷阱*：这五条我都做了红-绿（退回错误版本、看它变红、记录红字）。其中
`test_the_edit_message_call_matches_the_route_reply` 的第一版用
`"title: string | null" not in` 做否定断言，而 `conversation_title: string | null`
**包含**该子串——它会在正确代码上误报。改成解析泛型参数、比对字段集合才对。

### 2.50 MCP 与工具目录：新增的执行通道必须复用既有守卫

> 2026-11-28 新增。工具/MCP 落地后，"模型可以动手"的通道从内置工具一条扩成了
> 三条：**内置 16 个工具**（`backend/core/agent_declarations.py` 声明 + 前端镜像
> `ui/src/lib/ported/chatTools.ts`，两侧集合由
> `test_frontend_contracts.py::test_the_frontend_and_backend_agree_on_the_tool_catalogue`
> 钉住）、**MCP 服务器**（`backend/core/mcp_registry.py` 登记、
> `backend/core/mcp_client.py` 传输、`backend/core/mcp_tools.py` 接入声明与执行）、
> **本地工具包**（`backend/core/tools_dir.py`，用户往数据目录的 tools 子目录放
> `tool.json` manifest）。三条通道的守卫都是复用，不是重新发明。

**规则。** 七条，缺一条就是把已付过学费的缺陷在新文件里重新引入一遍：

(a) **stdio spawn 在每次运行时都重新解析 `argv[0]`。** 注册表保存时的校验
（`validate_server` 走 `which_on_path`）不算数——注册表是数据目录里一份**手编
JSON**，PATH 会变、文件会被删。实测在 backend CWD 种一个同名 exe 后，裸名会按
**父进程**的 cwd 解析（§2.37④ 的同类缺陷在 MCP 路径上原样复现）。所以每次
spawn 重走 `which_on_path`，解析不出就拒绝；工具包执行同理复检。不信任任何
"扫描时/保存时验过一次"的缓存。

(b) **子进程环境 = `sanitized_child_env()` 打底 + 用户 env 叠加。** 用户配置的
值赢，但 `LUNARSHROUD_*`（会话令牌）必须先被剥掉（§2.4）；工具包走
`minimal_child_env()`（`agent_commands` 里的允许清单收紧版，实测继承环境会把
`OPENAI_API_KEY` 泄进工具结果）。`mcp_client` 与 `tools_dir` 都不得把原始环境
直接交给子进程。

(c) **HTTP 传输（sse / streamableHttp）必须 `trust_env=False` +
`follow_redirects=False`，且回环判定独立于注册表校验。** 一次回环 RPC 不得绕道
系统代理（§2.10），也不得静默跟到一个审批卡没显示过的主机。注册表是手编的，
客户端**每次调用**都重新检查 URL 是否回环；远端需要
`LUNARSHROUD_ALLOW_REMOTE_ENGINES=1`，与引擎注册表同一开关（§2.38）。

(d) **MCP 调用恒按 `high` 分级，与档位无关。** 第三方工具行为不可知，`delegate`
档因此每次都问（分级出自 `mcp_tools.MCP_TOOL_RISK`，不是逐个标）。已知边界
（诚实披露）：`auto` / `full` 不询问是四档拨盘的定义本身（§4）。
`disabled_auto_approve_tools` 的语义是"**连会话内免批准都不许**"：聊天执行端点
的语义就是每次一张卡，UI 不得为这类工具提供"本会话总是允许"选项——
`ChatPage.canSessionAllowTool` 只对 16 个静态内置工具放行，`mcp__` / `tool_`
前缀与 `web_search` / `web_fetch` 一律不提供；工作台循环里的 `allow_session`
短路由目前仍由 `agent_batch` 的通用逻辑处理，这是披露过的边界，不是"已闭合"。

(e) **工具包默认停用、有错的包拒绝启用、执行时复检。** 启用状态写在数据目录的
`tools-state.json`，**永不回写**用户的 `tool.json` manifest（覆盖手写内容等于
毁掉 diff）。`command` 与 `args` 完全由 manifest 固定——本 wave 模型不能提供
argv（模型提供的 argv 是命令注入的第一个来源）。wire 名 `tool_<pack>` 与 MCP 的
`mcp__<server>__<tool>` 一样是动态名，**不进**静态目录镜像。

(f) **env 的值在每一条响应路径上都是掩码。** 目录 API（`backend/api/tools.py`）
与任何回显注册表的地方只出键名或掩码（§2.40 的同一纪律——"只修 GET"在这里
等价于没修）。

(g) **离线契约覆盖这三条通道。** `mcp_enabled` 默认 `False`（`DEFAULT_CONFIG`）；
离线门禁的回环字面量扫描必须把 MCP 模块扫进去；工具包是"本地 manifest 里的一条
固定命令"，构造上不联网。目录 GET 是 cache-only 的：渲染一张工具页不得有
"顺带起了三个 MCP 服务器"的副作用，探测/刷新必须是显式 POST 动作。

*为什么*：§2.1 / §2.4 / §2.10 / §2.37 / §2.48 的每一条教训都是在**当时的**
执行通道上付过学费的。加一条新通道时最廉价的写法永远是"在新文件里自己写一套"，
而那正是把裸名劫持、令牌外泄、代理绕道、静默重定向在新通道上原样复活。

*钉它的测试*：`backend/tests/test_mcp_client.py`（23 条，含 CWD 植入件拒绝、
环境回显清洗、超时杀整树）、`backend/tests/test_mcp_registry.py`（49 条）、
`backend/tests/test_mcp_tools.py`（25 条，high 分级 + slug 消歧 +
`auto_approve_blocked`）、`backend/tests/test_tools_dir.py`（28 条）、
`backend/tests/test_tools_catalog.py`（14 条，鉴权 + env 掩码）、
`backend/tests/test_chat_mcp_integration.py`（16 条，代理合并 + 执行门禁）、
`backend/tests/test_builtin_tool_expansion.py`（49 条，沙箱拒绝 + 记忆往返）、
`backend/tests/test_offline_contract.py`（MCP 模块的回环扫描与默认值）；前端
`ui/tests/toolSelection.test.ts`、`ui/tests/toolActivity.test.tsx`、
`ui/tests/composerPillInspector.test.tsx` 与浏览器验收
`ui/tests/browser/composer-pills.spec.ts`、`ui/tests/browser/tools-page.spec.ts`。

### 2.51 参数编辑器只放"启动模型"需要的参数，说明在 `?` 里

**规则。** `ParamMeta` 的作用域由 `GROUP_SCOPE` 从 `group` 派生并随 schema 下发
（`launch` / `runtime` / `service` / `conversation`）；启动编辑器只渲染
`launch`。采样（`runtime`）在对话检查器逐次调，监听地址与密钥（`service`）
属于 API 服务页，工具/MCP 开关（`conversation`）属于会话与设置。每一行**只有
一个控件高**，说明放在标签后的 `?` 里，不再有"展开说明"链接与常驻摘要行。

*为什么*：92 个参数各带一行摘要和一个展开链接，用户的原话是"哪怕拼命滑动鼠标，
可能也得很长时间才能见底"。LM Studio 能在两下滑动里过完，是因为它一行一个控件、
散文在 `?` 后面。空间不是审美问题——它决定用户会不会去调参数。

*钉它的测试*：`test_reliability_features.py::test_every_parameter_declares_a_scope_and_only_launch_is_editable`
（每个 group 必须有作用域；sampling/server/agent 不得是 `launch`；
`ctx_size`/`n_gpu_layers` 必须是 `launch`）；`ui/tests/browser/settings-and-params.spec.ts`
（默认只有一组两个控件、采样分组不出现、单行高度 `getBoundingClientRect` ≤ 40px、
说明在 `?` 里且"展开说明"文本为 0）；`ui/tests/permissions.test.ts` 钉住前端
按作用域过滤的入口。

### 2.52 "按模型记住设置"存在后端，且勾选框必须双向生效

**规则。** 参数记忆写 `data/model-defaults/md_<hash>.json`（`/api/models/defaults`
的 user 层），不是 localStorage。勾选：进入模型时恢复 user 层，启动成功后写入；
不勾选：**两边都不做**。清除只走 `DELETE /api/models/defaults`。

*为什么*：localStorage 版本有三处实测缺陷——换机器/清缓存即丢；勾选框从不被读
（取消勾选照样保存照样恢复）；用户套用的显式参数会被记忆恢复覆盖。而预设那一层
（`presets/*.json`）被整体移除，正是因为它要求用户"记得保存、记得命名、记得选"，
而 everyday case 只是"这个模型上次怎么跑的"。记忆跟数据目录走，才会跟着备份与
迁移一起移动。

*钉它的测试*：`test_frontend_contracts.py::test_the_preset_feature_is_gone_from_every_layer`
（预设的路由/页面/客户端/导航全部不得存在，且替代路径的四个调用点必须存在）；
`test_extra_args.py::test_per_model_defaults_reject_managed_flags`（受管控参数不得
写进模型设置）；`ui/tests/browser/settings-and-params.spec.ts` 的
"remembered settings come back, and a launch lands in the conversation"（读回
`GET /api/models/defaults`，不看表单文本）。

### 2.53 启动成功必须离开编辑器、进入对话，并绑定新实例

**规则。** 参数编辑器与模型库的"启动"路径在 `instancesApi.create` 成功后：
关闭对话框 → 写 `handoff.requestChatInstance(instance.id)` → `navigate('chat')` →
toast 带**真实** `{name}`/`{port}`。`ChatPage` 消费该 handoff，优先绑定这个实例。

*为什么*：旧行为是对话框留在原地、右下角弹一个占位符未替换的 toast
（`dash.launched` 被无参调用，屏幕上显示字面量 `{name}（端口 {port}）`），
用户还得手动关窗、手动切页，然后聊天页可能绑到"另一个正在跑的实例"。

*钉它的测试*：`ui/tests/browser/settings-and-params.spec.ts` 的同一条用例
（对话框消失、composer 可见、POST body 带记忆值、toast 含真实端口）。

### 2.54 权限四档必须贯通聊天执行端，联网工具始终逐次批准

**规则。** `POST /api/chat/tools/execute` 与 `/preview` 接收 `permission_level`，
经 `tool_permissions.normalize` 校验后传给 `agent_tools.run` / `agent_preview.describe`；
`full` 是唯一**不要求**已授权目录的档位。前端 `requiresApproval()` 决定是否渲染
批准卡；`web_search` / `web_fetch` 在任何档位都返回 true。没有工作目录时仍声明
**无需文件系统**的工具（联网、记忆、思考）。

*为什么*：四档只在 `agent_registry`（一个产品里不存在的界面）被读过，聊天执行端
恒用默认 `request`——设置页改档位对用户可观察的行为零影响。而"无工作目录则零
声明"让联网搜索的图标看起来可用、点下去什么也不发生。

*钉它的测试*：`test_chat_mcp_integration.py` / `test_chat_tool_loop.py`（执行门禁）、
`ui/tests/permissions.test.ts`（四档 × 读/写/高风险/联网；无根时的声明集合）。

### 2.55 壁纸只有一层图像 + 一个可选遮罩，且"可见度"就是图像 alpha

**规则。** `wallpaper_visibility`（0–100）直接是图像透明度；`wallpaper_fade` 用
`mask-image` 做渐隐，**不得**再叠一层主题色渐变。`chat_background_opacity` 与
`background_whole_window` 已被取代，不得重新出现。

**`wallpaper_conversation_visibility` 是同一个 alpha 的第二个取值，不是一层遮罩。**
唯一那层图像由 `body::before` 画；会话内按该值重设它的 alpha（`App.tsx` 的
wallpaper effect），**转写区不得挂载自己的壁纸副本或画布 scrim**。

*为什么*：旧渲染把同一个滑杆在两条渲染路径上解释成两种含义（"遮罩多厚"与
"scrim 多少"），并叠了四层主题色（图像 `1-o`、恒定 46/16/46 渐变、面板 58%/
44%、会话 35%），所以同一张图在首页与对话里看起来是两张；用户对照 Unsloth 的
原话是"同一张壁纸，渲染出来是一种效果，在我们这又是另一种效果"。

**2026-11-30 的第二层根因**：`ChatThread` 里还留着**第二套壁纸实现**
（`BackgroundLayer`：自己的图像副本 + `--canvas` scrim = `1 - 对话可见度`）。
默认值 `0` 让它算出 **opacity 1.0**，即整片转写区被实心画布盖住；而"只在参数选择
时才露出原貌"正是因为那个对话框把 `ChatPage` 卸载了。用户的原话是
"不透明浮层仍然存在…仅有在参数选择的时候会漏出原貌"。同一个渲染职责一旦有两处
实现，两处就会各自解释同一组设置——所以要删的是**那一整套**，不是调它的数值。

*钉它的测试*：`test_regressions.py::test_wallpaper_visibility_and_blur_are_ranged`
（新键区间 + 闭集 + 旧键必须不存在）；`ui/tests/browser/scheduled-and-projects.spec.ts`
的 `the whole-window wallpaper paints a real layer behind the app`（层是
`fixed`/`pointer-events:none`/body 透明/`background-size` 跟随 fit/`mask-image` 是渐变）
与 `the conversation visibility is the picture alpha, not an opaque veil`
（写真实配置：首页 alpha = 80，进会话后 alpha = 25，且
`chat-background` / `chat-background-scrim` 必须**不存在**）。

### 2.56 项目的 `working_folder` 在**创建与移动**两条路径上都必须变成 `tool_root`

**规则。** 在项目内新建会话继承 `working_folder`；把已有会话移入项目同样写入；
移出或删除项目时**只清理等于该项目目录的 `tool_root`**（用户自己选过的目录不动）。

*为什么*：项目模型里"有工作目录"就是 Agent 能力本身，而此前只有创建路径继承，
移动路径不继承——于是唯一给已有会话授权的办法是删掉重建，"移入项目"是个静默
无效的操作；而删除项目会把不该撤销的授权一起撤掉。

*钉它的测试*：`test_projects.py` 的三条（指派继承、用户自选目录不被清除、
删除项目只清继承值）。

**项目创建只有一个入口：项目区.** 2026-11-30 用户再次指出"仍然可以通过对话进行
项目新建"。对话 `⋯` 菜单里曾有一个"新建项目"，夹在"导入"和两条清理命令之间——
一个功能藏在三步之外、紧挨着破坏性操作，于是"项目区"看起来只是展示。
现在 `project-create-open`（项目区标题栏）是唯一创建入口，对话行里只保留
**把已有会话移入项目**（`chat.projectAssign`），因为那是会话自己的属性。

*钉它的测试*：`test_frontend_contracts.py::test_project_creation_has_exactly_one_entry_point`
（正向断言项目区入口存在、反向断言菜单块里没有 `chat.projectCreate`、且断言
`chat.projectAssign` 仍在——只测"删掉了"的套件分不清"入口消失了"和"整个功能没
了"）。红-绿已实测：把菜单项加回去，该用例立刻在切片断言上变红。

### 2.57 `open_path` 只开文档与文件夹，绝不启动程序

**规则。** `open_path_verdict` 必须拒绝可执行后缀（`exe/com/bat/cmd/ps1/psm1/
vbs/vbe/js/jse/wsf/wsh/msi/scr`），并保持既有的绝对路径、UNC、URL、存在性检查。

*为什么*：`ShellExecuteW` 对 `.exe` 就是**启动进程**，对 `.ps1`/`.bat`/`.cmd` 是
交给 shell 执行。这条命令背后全是"在文件夹里显示"之类的按钮，所以一个落到那些
字段里的路径会让**一次点击变成代码执行**——而那次点击正是用户以为的"同意"。
外部审计 M6（2026-11-29）指出此前没有任何后缀检查。

*钉它的测试*：`src-tauri/src/lib.rs` 的
`open_path_refuses_to_run_an_executable_file`。它**真的创建**这些文件再断言被拒，
否则 `exists()` 分支会让断言通过、什么也没证明（同类陷阱见 §2.37 的裸名劫持）；
同一用例还断言同目录的 `.txt` 仍可打开，防止把守卫做成"什么都不许开"。

### 2.58 `web_fetch` 拒绝链路本地与云元数据地址

**规则。** `web_fetch.validate_url` 拒绝 `169.254.0.0/16`（含
`169.254.169.254`）、IPv6 链路本地，以及 `metadata.google.internal` 等已知
元数据主机名。**回环与私网保留**：用户跑本地文档服务是正常用途，而批准条会显示
完整 URL。

*为什么*：fetch 的 URL 来自**模型**，控制手段只有批准卡。云元数据端点不是网页，
它回答的是这台机器的实例凭据——"抓一个 URL"不该等价于"读走云上密钥"。
这是审计 M4（2026-11-29）的一部分。

*钉它的测试*：`test_web_search.py::test_fetch_refuses_cloud_metadata_and_link_local_addresses`
（双向：五条拒绝 + 三条放行，放行那半防止守卫退化成"拒绝一切"）、
`test_fetch_honours_the_system_proxy_but_never_follows_a_redirect`
（与 §2.48 同一条代理语义，此前 `web_fetch` 也错用了 `trust_env=False`）。

### 2.59 启动请求体不得携带启动器拥有的参数（否则端口范围是死的）

**规则。** 任何 `POST /api/instances` 的 `params` 都不得包含
`LAUNCHER_OWNED_KEYS`：`model` / `model_dir` / `host` / `port` / `api_key` /
`cors_origins` / `path` / `log_file` / `extra_args`。前端两处启动调用点
（参数编辑器 `ParamsPage`、模型库「立即启动」`ModelsPage`）都必须经
`withoutLauncherOwnedKeys()`（`ui/src/features/params/dependencies.ts`）。

*为什么*：`GET /api/params/defaults` 返回**全部 92 个参数的默认值**，其中包含
`port: 8080`。编辑器用这个字典来填表单，然后曾经把整个字典当启动体提交。
`ProcessManager.start_instance` 把 `port != 0` 读作"调用方指定了端口"，于是
**完全跳过 `find_available_port()`**，`instance_port_start` 从来没被读取过。

2026-12-03 用户实测报告："锁定 8080 端口，实际端口修改无法生效"——
`config.json` 里 `instance_port_start` 已改成 8081，命令预览仍是 `--port 8080`。
而且 `port` 属于 `GROUP_SCOPE[SERVER] = "service"`，编辑器不渲染它，
所以用户**连一个能改的输入框都找不到**。同一个请求体不带 `port` 时分配到
**8081**，带 `port: 8080` 时分配到 **8080**（真后端实测）。

同一个概念在两条路径上各写一份，是这个缺陷的形态：受管键清单**早就在**
「按模型记住设置」路径上用了（`PUT /api/models/defaults` 对这些键回 400），
但启动路径有自己的一份拷贝，而且漏了。

*一个测试陷阱*：第一版测试只测 `withoutLauncherOwnedKeys` 这个**纯函数**——
把调用点的过滤退回去，测试**依然全绿**。所以门禁必须钉在**调用点**上：
`test_frontend_contracts.py::test_every_launch_call_site_strips_launcher_owned_params`
扫源码里每个 `const body = {…}` 是否经过过滤。红-绿已实测（退回后报
`ParamsPage builds its launch body without withoutLauncherOwnedKeys`）。

*边界*：`extra_args` 也在这张表里，但**理由与其余键不同**——它本身是一串 CLI
token，真正的守卫是 `param_builder.find_forbidden_extra_args`（`--port` 已在
`security_controlled_flags()` 里，实测被拒）。把它一起剥掉是为了让"启动体不含
启动器拥有的参数"成为一句可以按字面检查的话，而不是"除了 `extra_args` 以外"。


## 3. 发布镜像与门禁
`github/` 是**精选的公开镜像**，不是工作树快照。任何被镜像文件的改动，
改完必须：

```bash
python tools/check_release_mirror.py --apply   # 同步
python tools/check_release_mirror.py           # 复查，必须 CLEAN
```

门禁是 **fail-closed** 的：读不了的文件、超大的文件一律按命中处理。
不要为了通过而放宽规则，要为了通过而**修内容**。隐私扫描覆盖
UTF-8 / UTF-16LE / UTF-16BE / latin-1 以及 gzip/zlib 容器——所以"把路径写进
二进制或压缩文件"也不是出路。

镜像目录本身缺失时必须非 0 退出（只有在公开镜像自身里运行时才用
`--allow-missing-mirror` 显式跳过）；`--apply` 必须先做隐私/禁用规则预检，
任何命中都在**写入前**中止——不能先把私有内容复制进 `github/` 再报错。

**刻意不发布**（在 `CURATED_EXCLUDES` 里有规则，不是靠记忆）：
内部审计文档、AI 编码工具的配置与忽略文件、`data/`、`tmp/`、一切构建产物。

### 3.1 不要在 `github/` 里跑测试或 lint

验证"镜像能否独立构建"时，**不要 `cd github && pytest`**：一次运行就会留下
`__pycache__/`、`.pytest_cache/`、`.ruff_cache/`，而 AI 编码工具的钩子还会写
`.mimosa/hook-state/*.json`——后者含用户目录下的绝对路径。
下一次门禁会报 121 条"禁用路径" + 115 条隐私命中（2026-11-03 实测），
看起来像镜像被污染了，其实只是刚才那次验证的副产物。

正确做法：`pytest --cache-clear -p no:cacheprovider` 并设
`PYTHONDONTWRITEBYTECODE=1`，或在**副本**里跑；跑完无论如何都要复查门禁。
`__pycache__` 与缓存目录不在镜像清单里，所以它们不会让"缺失/漂移"变红，
只会从"禁用路径/隐私面"侧面炸出来——这两种红字的原因完全不同，别混淆。

### 3.2 安全扫描的 5 条路径穿越是误报，别再"修"

2026-11-30 完整扫描（`completeness: complete`，655 文件、0 读取失败、
0 解析失败）报了 5 条 high 的 CWE-22，全部在 **`tools/`** 下的本机调试脚本：

`cdp_screenshot.py:38`、`cdp_tester.py:49`、`chat_helper.py:144`、
`click_iframe.py:42`、`eval_knowledge_retrieval.py:224`。

**判断依据（两条，都可复核）**：

1. **输入来自开发者自己的命令行**。前四个的路径是 `sys.argv[1]` / `sys.argv[2]`
   （"截图存到哪"），第五个是 `os.path.join(REPO, "tmp", f"eval-server-{port}.log")`
   而 `port` 是整数。没有一处接受网络或模型输入。
2. **这五个文件不属于产品**。它们全部在 `tools/check_release_mirror.py` 的
   `CURATED_EXCLUDES` 里（本机 WebView2 调试、iframe 点击、检索评测），
   公开镜像里不存在。

扫描器按"变量名进入 `open()`"匹配，不看变量来源——这类规则在**工具脚本上**
必然误报。不要为了让数字变绿去给调试脚本加路径校验，那是给不发布的代码
增加维护面；也不要把规则关掉，它对 `backend/` 是有效的（本轮同样扫了
`backend/` 与 `ui/`，一条都没报）。

**下次扫描若出现 `inconclusive`**，先看 `errors` 而不是 `findings`。本轮
两次 `inconclusive` 都出在扫描器自己的环境上：一次是临时调试文件创建后已删除
（`changed_file_unreadable`），一次是新文件不在基线快照里
（`baseline_snapshot_unreadable`）——**都不是代码问题**，重跑即可。

**2026-11-30 深度扫描（v2.1.1 发布前）追加两条事实**：

- 深度模式报 **7 条**（不是 5 条）：多出的两条是对同一条数据流的**跨文件调用链**
  分析（`capture_screenshot` 的入口：`cdp_screenshot.py:48`、`cdp_tester.py:168`，
  两者都是 `sys.argv[2]` → `capture_screenshot(out)` → `open(out, "wb")`）。
  结论不变——同 5 个文件、同一类误报。
- **7 条里 0 条在 `tools/` 之外**，5 个文件 0 个在公开镜像里。这条比"我读过代码"
  更硬，可以每次用一行命令复核：
  `findings.json` 里 `location.path` 不以 `tools/` 开头的条数必须为 0。

但要注意深度扫描这次的 `run_status` 是 **`inconclusive`，原因是"部分分析阶段
未能完整覆盖"**，且 `errors` 为空、没有任何具体错误条目。这与前两次的
`changed_file_unreadable` 不同：**它不是一个可以修的环境故障，而是"这次别把
全绿当成已证明"**。所以发布说明里不得引用这次扫描作为"已验证安全"的证据——
它只证明"已知的 7 条都在不发布的调试脚本里"，不证明"没有别的"。

## 4. 产品边界（不要重新提议）

- **不提供预设（2026-11-29 删除整条通道）。** 预设要求"记得保存、记得命名、记得
  选"，而 everyday case 只是"这个模型上次怎么跑的"。替代品是参数编辑器底部的
  **按模型记住设置**，存后端的 `data/model-defaults/md_<hash>.json`（跟着数据目录
  走，因此跟着备份与迁移走）。不要以"跨机器搬运一套参数"为理由重新引入预设：
  需要一个可分享的配置时，导出该模型设置文件即可。历史记录里的 `preset_id`
  列保留只读兼容，写入恒为 NULL。
- **不打包、不自动下载 `llama-server`。** 每人环境不同，llama.cpp 自己按环境
  发布了预构建版本；默认路径留空 + README 指引获取方式，是刻意的。
- **模型下载器是"可选、默认关闭"，不是内置能力**（2026-11-26 产品决策）。
  这条替掉了此前"永不下载"的绝对表述，边界收紧为：
  `docs/OFFLINE.md` 的"无模型下载器、无远程目录"仍然默认成立；一个下载器只有在
  用户**显式开启**并**自填源**之后才可用，且必须满足：流式写 `.tmp` 边算 sha256、
  摘要匹配后才 `os.replace`；记录每个预期文件的**声明大小**（否则"续传是空操作"
  会被判成成功）；取消用独立 marker、读取 fail-closed；镜像回退失败不得把整体判为
  终态；取消不是镜像失败。训练/图像/视频/音频生成**不做**——它们要 torch/CUDA 栈，
  会把 40 MB 便携包变成数 GB，并让离线承诺无法成立。
- **语音（本地 STT + 系统 TTS）、内置浏览器、电脑操作**：前两项与电脑操作**已实现**
  （2026-11-26，随 2.1.1 落地；此前这一条写的是"已列入产品范围"，读者会以为
  还没做）。三者的形态不同，且形态本身就是边界：
  - **语音（已实现）**：STT 交给**用户自己运行**的 OpenAI 兼容转写服务（whisper.cpp
    server / faster-whisper-server），启动器不内置 whisper —— 本地跑它需要
    torch/CUDA，会把 40 MB 便携包变成数 GB。录音走 `MediaRecorder` 而**不是**
    `SpeechRecognition`（后者在 WebView2 里由微软云提供，会静默违背离线承诺）。
    TTS 走 WebView2 自带语音，不下载模型、不联网；voice 列表必须监听
    `voiceschanged`（Chromium 异步填充，挂载时读一次拿到的是空列表）。
    **不要**改为内置模型。
  - **不做内置浏览器**（2026-11-26 裁定）。应用内加载任意网站要放开 CSP 的
    `frame-src`，而承载会话令牌与管理界面的正是同一个 WebView；iframe 也不行
    ——多数站点 `X-Frame-Options: DENY`。外部链接一律经
    `open_external_url`（`ShellExecuteW`）交给系统浏览器，`on_new_window`
    处理器已注册。**不要**为了"内置浏览器"放开 `frame-src`。
  - **电脑操作（已实现）**：策略层 `backend/core/computer_use.py`，驱动层
    `backend/core/computer_use_win32.py` **在后端用 ctypes 直连 GDI + `SendInput`**。
    刻意**不是** Rust 命令：后端是独立进程，走外壳需要新增一条带自己鉴权的 IPC
    通道，而 `ctypes` 已经够用且能被 46 条边界测试在无显示器环境下覆盖。想"顺手
    重构成 Rust 命令"之前先读这段。四条边界缺一不可：默认关闭；白名单是必要条件；
    **内置阻止名单优先于白名单**
    （shell / 密码管理器 / 登录界面永远不可点）；**每次注入前检查指针是否在
    屏幕角落**（用户据此收回控制权）。坐标越界必须**拒绝而不是夹取**。
- **工具权限有四档，但档位只调"谁批准/能触达哪里"，不调四条完整性边界。**
  （2026-11-27 修订。此前这里是"不提供自动运行/完全访问档位"，理由是 §2.37 的
  逐次批准是结构性不变量。用户明确要求按 Agent 工作台的通行做法分档放权，且
  "过于谨慎"本身有代价 —— 一个不能按信任程度分档的工具，用户只会去找更宽松的
  替代品。）

  四档（`backend/core/tool_permissions.py` 是唯一真相，`agent_tool_permission` 是配置键）：
  `request` 逐次批准（默认，与引入档位前的行为完全一致）· `delegate` 常规写入
  自动执行、只对 `preview.risk == "high"` 询问 · `auto` 不再询问但仍只能在授权
  目录内 · `full` 不再询问**且**解除授权目录限制。

  **四条边界在任何档位下都不变**，因为它们不是"信不信任这次运行"而是"运行模型的
  这套系统是否还完整"：①`argv[0]` 仍经 `which_on_path` 解析成绝对路径（裸名交给
  `CreateProcess` 会让**父进程**的 cwd 决定执行什么，§2.37④）；②子进程环境仍经
  `sanitized_child_env()`；③仍不带 shell（`shell=True` 是另一种执行模型，不是
  更强的权限）；④UNC/网络共享路径仍被拒绝（那是出站连接，不属于 `full` 放宽的
  "本机哪个位置"）。未知档位**拒绝**而不是夹到最近一档。

  档位存在 run 上而不是每次读配置：一次运行保持它开始时的档位，中途改配置只影响
  下一次。钉它的是 `backend/tests/test_tool_permissions.py`（含"四条边界与档位
  无关"的正向断言，以及 `full` 必须真的能读授权目录外的绝对路径 —— 只测拒绝的
  套件分不清"`full` 生效"和"所有路径都被拒"）。
- **Agent 工具 + MCP + 工具包是产品能力，边界是"默认关闭、用户配置、回环默认、
  逐次批准"**（2026-11-28）。16 个内置工具随产品发布；MCP 服务器与工具包则
  **永不**捆绑远端目录、**永不**自动安装——MCP 是"用户已经在跑的服务"的登记表
  （§2.38 的同一条纪律），工具包是用户手写进数据目录的 manifest。MCP 端点默认
  只接受回环地址；MCP 调用恒按 `high` 分级、`delegate` 档每次都问；工具包默认
  停用、执行时复检。三条通道的执行守卫必须复用（§2.50），且不提供任何"应用内
  浏览/安装 MCP 市场"——那会把"用户配置"变成"供应链入口"。
- **双通道是硬要求**：既能 clone 源码自己编译，也能拿到装好即用的**免安装**
  便携包（`release/*-portable-x64.zip`）。只在一条通道上工作的改动算缺陷。
- **不提供安装包（NSIS 已移除，2026-11-05 决定）。** 这不是"某次发版不必交"，
  而是**通道整体删除**：`src-tauri/nsis/` 已删，`tauri.conf.json` 的
  `bundle.active` 为 `false` 且没有 `targets`，发布工作流用
  `tauri build --no-bundle`，`release.yml` 还会在产物里出现 `.exe` 时**主动失败**。
  理由：未签名的 per-user 安装包带来独立的 SmartScreen 拦截、卸载钩子、沙箱/
  受限令牌下的目录权限问题，而它面向的人群与便携包完全相同；维护两条分发链路
  却没有第二条的验收能力（安装/卸载往返需要干净机器，长期做不到），收益低于风险。
  早先（2026-10-28）的口径是"非必交、保留配置随时可重建"，实践下来那条口径
  只会让文档与工作流互相矛盾（README 说"不提供"、`release.yml` 却硬性要求
  "恰好 1 个安装包"否则发布失败）。**要恢复必须先同时具备**：代码签名
  （1.0 门槛）+ 干净机器上的安装/卸载往返验收 + 卸载钩子（清理 `webview2-data/`、
  `runtime-temp/`、`logs/`、`launcher-boot.log`、`debug.log`、
  `backend/backend-child.log`，且**绝不**删 `backend/data` 与 `%APPDATA%`/`%LOCALAPPDATA%`
  的用户数据）。三者缺一就不要重新引入。
  钉它的测试：`test_release_mirror_gate.py::test_release_workflow_publishes_the_portable_zip_and_no_installer`
  （双向：既钉便携包发布，也钉"不得再产安装包"——包括 `bundle.active` 必须为
  false、`targets` 不得回来、`nsis/` 不得回来、`--no-bundle` 必须在命令里）。
- 参数界面**跟随本机那份构建的能力**（`server_probe` + `capabilities`），
  不要把 llama.cpp 的 flag 列表当常量抄进代码。

## 5. 前端约定

> **2026-11-27 重写。** 本节此前整节描述 1.0 的 vanilla-JS 前端（`panel_views.emptyStateHtml`、
> `renderSidebarList(el, ctx)`、`appCtx.refreshList()`、`.panel-list-item`、`.sidebar-item`）。
> 那些符号在 2.0.0 随 `frontend/` 一起删除，`grep` 在 `ui/src` 里**零命中** ——
> 而本节属于"动手前必读"，等于让人照着已删代码的说明书干活。
> 这是 §2.34「文档说 A、代码做 B」最严重的一例：错的不是某个路径，是整节。

- **空态用 `EmptyState`**（`ui/src/components/ui/Feedback.tsx`），它区分"未配置"与
  "无匹配"两种引导。页面不要手写空态。
- **页面列表长在侧栏里，不是独立的一列。** 列表由页面模块导出、侧栏挂载；异步数据
  到达后必须 `invalidateQueries` 对应的 query key，否则列表停在"加载中"。
  逐字符输入的场景要保住搜索框焦点与光标（见 `SettingsSheet` 的搜索、
  `ChatSidebarList` 的会话搜索）。
- **列表项用 `.panel-list-item` 这一类语义类名**，不要复用 `.sidebar-item`
  （后者是页面入口的选择器：`navigateTo` 绑定、导航计数、`aria-current` 都按它查）。
- **页面是 `React.lazy` 分块**，在 `ui/src/app/PageHost.tsx` 的 `ROUTES` 里注册。
  新增页必须同步四处：`PageId`（`ui/src/lib/stores/ui.ts`）、`navigation.ts` 的
  `NAV_GROUPS` 或 `SECONDARY_ITEMS`、`nav.<id>` 译文、以及该页的浏览器验收。
  `ui/tests/i18n.test.ts` 会逐个路由断言译文存在。
- **服务端数据进 TanStack Query，不进 zustand。** 一个数据集两份 store 会让面板与
  页面各说各话（1.0 的老毛病）。
- 后端错误消息一律经 `i18n.localizeBackendError` 呈现；新增后端错误文案时
  **必须**同时补 `ERROR_PATTERNS` 与中英两份字典（有 key 奇偶性测试兜底）。
- **`apiGet<T>` 不做运行时校验**（末尾是 `return payload as T`），所以手写的响应类型
  必须由 `test_frontend_contracts.py` 与路由源码双向对账（§2.41 / §2.46）。
- 令牌只经 Tauri IPC 获取（`get_backend_session`），不得出现在前端源码或 URL 里。
- **原生弹窗一律用 `PathInput`**（`ui/src/components/ui/Input.tsx`）；不要手写
  `window.__TAURI__` cast，也不要为"取消"编造一个清空语义。
- **`window.prompt` 在 WebView2 里立即返回 `null`**，任何"先 prompt 再判断"的写法在
  打包态都是静默空操作。要输入就用内联输入行（见 `ChatSidebarList` 的项目创建、
  `SystemTab` 的运行时重命名）。

## 6. 验证纪律（本项目按这条验收）

1. 声称"修好了"之前，必须给出**跑过的命令与它的输出**，不是推理。
2. 回归测试要做**红-绿**：把修复退回错误版本，测试必须变红；
   只"写完就绿"的测试可能什么都没测（本项目出现过两次）。
3. UI 改动要真开浏览器看渲染，console 里的报错算失败；纯接口测试测不到
   同源/跨源差异、测不到 WebSocket 握手、测不到 PowerShell 版本差异。
4. **"全绿"不等于"能用"。测试替身证明不了产品可用性。**
   2026-11-03 事故：报告了"903 测试全绿、打包后端可启动"，用户实测却发现
   **换模型发不出消息、新建会话必失败、右栏压住正文、应用关不掉**。四个缺陷
   全都在真实路径上，而当时没有任何一条测试跑过"真实 llama-server + 真实
   WebView + 真实操作序列"：

   - `TestClient` 不经过浏览器 CORS 层，所以"跨源 500 缺 CORS 头 →
     `Failed to fetch`"这条链永远测不到（`test_auth_coverage.py` 全部同源）；
   - `FakePopen` 不会返回 500，所以"数据库只读 → 所有保存都失败"测不到；
   - 断言 `.chat-inspector` 存在，测不到它右边界跑到 1052px 而容器只有 900px。

   因此：**凡是"用户会看到"的行为，验证必须用真实后端 + 真实浏览器/窗口跑一遍
   那条路径**，并读**存储状态与几何数值**（`getBoundingClientRect`、DB 行数），
   不是读界面文本、也不是读"元素是否存在"。替身与 TestClient 只用于单元层回归。
   现有接缝：`tools/dev_backend.py`（隔离数据目录）、
   `ui/tests/browser/layout-persistence.spec.ts` 与 `ui-scale.spec.ts`（真实几何：
   `getBoundingClientRect` 与后端存储状态，不是界面文本）、
   `LUNARSHROUD_TEST_SERVER`（可选真实 llama-server 路径，没给就整条 skip）。

5. **错误绝不能因为落库失败而被伪装成网络故障。** 2026-11-03 实测：三个
   SQLite 库同时只读（日志里 `readonly database` 出现 **116 次**），启动期
   `init_db()` 的失败被 `except Exception` 吞掉，后端照常起来、界面完全正常，
   而每次保存都 500；前端因为跨域 500 缺 CORS 头只看到 `Failed to fetch`。
   三层掩盖叠加，用户拿到的信息量是零。所以：存储层错误必须翻译成带
   `code` 的 503，**所有错误响应都要带 CORS 头**（`main.py`
   `_storage_error_response` + `unhandled_error_handler`），并且启动时用
   真实写事务探测（`sqlite_recovery.probe_writable`）把"不可写"记成 ERROR。

6. **错误文案映射不得吃掉真实字段名。** 同一天的第二层掩盖：`seed: null`
   触发 `seed must be a number`，而 `i18n.mjs` 的宽泛正则
   `/must be a number|must be a string|.../` 把它翻译成"知识库设置无效" ——
   用户根本没有知识库。通用类型错误现在走 `err.invalidValue` 并**保留后端
   原文**，知识库专属正则只匹配真正与知识库有关的措辞。

7. 测试不得写真实 `data/`。`backend/conftest.py` 在任何测试模块导入 `config`
   之前把 `DATA_DIR` / `HISTORY_DB` / `PRESETS_DIR` 重定向到会话级临时目录；
   进入 lifespan 的测试会建库、清洗密钥并收口历史状态，一旦漏掉就会改写用户
   数据（2026-10-17 实测发生过）。`test_regressions.py::test_test_suite_never_uses_the_repository_data_directory`
   钉住这一性质。
8. **测试必须自密闭，不得依赖继承的 `%TEMP%` 可写。** 受限令牌/沙箱下测试
   二进制写 `%TEMP%` 会被拒绝（2026-10-18 核验：同一份代码在作者机器 20/20、
   在核验环境 16/20）。测试目录应放在测试二进制旁边（Cargo 刚写过、必然可写）
   或由夹具注入；清理失败要记录，不能用 `let _ =` 静默吞掉。
   证据：把 `TEMP`/`TMP` 指向不存在的路径后直接运行 Rust 测试二进制，
   `22/22` 通过。
9. **本机验收套件不得并行跑，也不得写死机器路径。**
   `ui/tests/browser/` 下的每个 spec 都对着**同一个后端的共享状态**（建库/索引/删库/
   改 config），所以 `playwright.config.ts` 固定 `workers: 1`、`fullyParallel: false`。
   本轮实测过两次跨 spec 污染：壁纸测试把 body 底色设成透明，导致 `core-paths` 的
   深浅主题对比失败；缩放测试留下 125%，导致 `a11y` 的键盘遍历预算不够。
   **任何写全局 config 的测试必须在 `afterEach` 复原**（见 `ui-scale.spec.ts`）。
   机器相关的输入只能来自环境变量
   （`LUNARSHROUD_TEST_EMBEDDING` / `LUNARSHROUD_TEST_KB`），没给就整条跳过 ——
   把绝对路径写进测试文件会把私人目录结构发布进 `github/` 镜像，而且让测试
   “只在一台机器上成立”。
10. **UI 验收必须读存储状态，不能只读界面文本。** 面板按自己的节奏轮询，一次
   小索引可能在下一个请求之前就完成；只看“界面变成空闲”既会在旧文本上立刻为真
   （假绿），也会在永远等不到闪现的中间态时超时（假红）。断言要读
   `GET /api/knowledge/{id}` 的 `status` + `updated_at`，再给界面一点追上来的
   时间。本项目 2026-10-23 两条都踩到了。
