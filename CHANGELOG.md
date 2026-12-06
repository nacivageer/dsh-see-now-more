# Changelog

本文件从 `0.0.4` 起记录；更早的版本见 GitHub Releases。

## [0.1.1-more.63] - 2026-12-06

### Added — 听声音按进程抓，不再「装聋」

- `listen.source: auto | device | process`（默认 `auto`）：`auto` 先按进程抓目标进程树，
  起不来回落整机回环，`status` 里写明回落原因；`listen.targetProcess` 指定进程名，
  不写就自动挑「当前正在出声、且不是播放器」的那个。
- 按进程抓的时候，自己的 TTS 从别的进程出来，根本进不了这条流，于是**不再读静音窗口**
  （`quiet-until.json`）。旧行为是每念一句就整段不听：40 字聋 16 秒，视频台词和用户
  说话一起丢；而且按段起点判，跨窗口末尾的那句也整段没了。
- 进程回环是纯 ctypes（`py/procloopback.py`），不新增运行时依赖；`pyaudiowpatch`
  只在整机回环那条路需要。目标进程退出后按名字重连 30 秒，接不上就报「声源没了」收工，
  **不静默回落**（回落会把 TTS 重新放进来）。
- `status` 的「听声音」行报当前声源（`声源 chrome.exe（按进程树）`）。

### Fixed — 回合进行中不再堆唤醒

- 主唤醒路径补上「目标会话正在跑一轮就不投」：改落一条待领说明，跟着下一次工具结果进来。
  以前它会排进宿主队列，回合结束后一起弹出来，每条都要回一整轮 —— 而且文案里的
  「上一句 say N 秒前」是按构造时刻算的，顺序还是乱的。
- 回合状态增加老化判定：`turn/end` 万一漏掉，30 分钟没有任何事件就按空闲算，
  循环不会从此再也不叫醒。

### Docs

- README 的「听声音」补「从哪听」（两个配置键、三档含义、回落时状态行长什么样），
  依赖表里 `pyaudiowpatch` 的口径改成「只影响整机回环」。

## [0.1.1-more.62] - 2026-12-06

### Added — `/seenowmore` 斜杠命令

- 主窗输入框直接开窗：`/seenowmore [on|off|status|show|hide]`。宿主侧执行，不提交用户消息、
  不消耗模型一轮；开窗后起采集并把常驻循环绑到当前会话，再投一句话告诉模型「眼睛开了」。
- 命令名带 `more`，避免和上游 `dsh-see-now` 的 `/seenow` 撞车；拿不到 `commands` 服务时静默跳过。
- `off` 关屏幕读取总开关 + 停循环 + 停采集，不关窗（窗仍是聊天窗，`relayTick` 继续收话）；
  写 `enabled` 时通过 `writeTuning` 的 `allowed` 临时放开这一个键，不扩设置页白名单。

### Added — 重启排队可取消，关窗先确认

- 设置卡：排队中（`queued` / `waiting-idle`）的「重启 DSH」变成灰色文字的「取消重启排队」，
  点下去写 `cancelled` 并让等待线程退出；执行中（`requested` / `killing` / `launched`）显示
  「重启进行中」不可点。点重启后卡片不再关闭，按钮就地变成取消入口。
- 排队中点主窗 ✕ 先确认：「已经通过悬浮窗排队重启dsh，关窗后需要重新开窗才能继续自动重启dsh，
  是否确认关闭？」。确认后关窗不取消排队；重新开窗时新窗接管 `waiting-idle` 继续。
- `restart.json` 新增 `cancelled` 相位；`status` 的「重启」行显示「上次：已取消」。
- 等待线程在等空闲的每一拍、以及进入 `killing` 之前各查一次取消；同一次取消只留一条窗内提示。

### Fixed — 设置页的信任栅栏

- 桌面版窗口打开设置页不再 403：`connection.admit` 放行后直接放行，不再叠加复刻栅栏；
  复刻栅栏（旧宿主兜底）不看 Referer，对齐内核 `isTrustedApiRequest`。
- `GET /status` 多一个 `trust.path`（`peer` / `legacy`），设置页显示「信任：内核 / 兜底栅栏」；
  403 时日志记 path + 固定短原因，不回显请求头。

### Docs

- README 补 `/seenowmore` 入口、重启排队取消 / 关窗确认、设置页「信任」行。

## [0.1.1-more.61] - 2026-12-06

### Added — DSH 设置页

- 设置 →「See Now More」一栏：状态（版本 / 配置路径 / 悬浮窗 / 依赖）、两组档位、「更多设置选项」
  清单与「打开悬浮窗」按钮。Host 侧新增 `GET /api/see-now-more/status`（只读），过来源栅栏
  （loopback / Origin / Referer，桌面前端走 `dsh-app://app` 转发的那条也认）。
- 两组档位可写回：**旧截图自动省略**（关 / 300→100 / 150→50，改 `imageTrigger` / `imageKeep`）、
  **闲置自动闭眼**（开 5 分钟 / 关，改 `idleCaptureMin`）。写回走
  `POST /api/see-now-more/config`，白名单三个键；写前留 `see-now.json.bak`，备份失败拒绝写；
  写后回读完整快照。
- 档位映射只在 Host（`src/settings-bundles.mjs`）：页面提交档位名，键名由 Host 展开；手改过、
  对不上任何一档的值显示「自定义」，不会被改回去。
- 悬浮窗设置卡底部加一行指回设置页；两边清单由跨文件一致性测试守。

### Changed — 朗读范围

- `say` 跟随朗读范围（之前只受「关」影响）：`off` 不念；`notify` 念固定句；`reaction` / `full`
  念正文。上游的 `say` 是「永远出声」，本仓的朗读范围接管了它。
- `reaction` 去掉「陪看循环在跑才出声」的门槛：它现在就是「念回复正文，超过 200 字换成一句
  长文提醒」，和上游 `say` 的原始行为一致。
- 显示名：`reaction`「陪看即时反应」→「简短正文」；`full`「精炼（可指定朗读某轮发言全文）」→
  「长文精炼」。值不变，旧配置不用改。
- 悬浮窗切档时弹一条系统提示，说明这一档怎么念（200 字边界、能不能点播全文）。

### Fixed

- `listen` 段的合法值被误报为越界：`silence: 0.6` / `maxSeg: 6` 这类非默认值会报「必须在区间内」
  （比较的是规范化结果与默认值，不是原值）；`pollMs` 越界退回默认值时又静默不报。两处都改成按
  原值判合法性。

### Docs

- README 的转写前提改成条件句：宿主加载了 speech-to-text 才自动用，否则读 `asr.json` 的 HTTP
  服务，两者都没有只降级成「没字幕」；设置页状态区的 `ASR ✓/✗` 探的就是这一项。
- 决策记录补「朗读范围两处修正」「切换朗读范围时弹系统提示」「状态页 `ASR ✗` 的成因」。

## [0.1.1-more.60] - 2026-12-04

### Added — Breeze 声音适配器（三档音色 + 固定句预渲染）

- 新增 `examples/voice-breeze-cli.mjs`：走 BreezeBlue 官方 CLI（`breeze tts`），按句子分三档音色 ——
  对话（短句 / `say`）、长文（超过 `longAt` 的精炼稿）、反应（`speakScope=reaction` 的即时反应）；
  任一把没填就跟着对话档走。
- 同一句（音色 + 指令 + 正文）走本地缓存，只合成一次；`prerender` 预热固定句，运行时零扣费、
  零网络往返。每日字数上限默认关（`0` = 不限），余额才是边界；正数只当保险丝。
- 语气指令没有默认值，示例只写占位符，由使用者自己填；合成前统一补终止标点（没有句末标点会
  硬断尾），`〔…〕` 重读标记翻成合成指令。
- `render()` 显式指定 wav 格式（不靠扩展名猜），供重启前后的窗播缓存使用。

### Added — 固定句体系

- 新增 `see_now({action:"announce", kind})`：七种 kind 分档，进度 / 求助 / 收尾走干练或诚恳，
  通知与反应档分开；收尾三类在「精炼」档跳过（回复本身会被念）。
- 新消息提示八句限定随机轮换，不与最近两次重复；「刚刚 / 又」只在 60 秒内出现。
- 预设四档变化时播一句；「游戏 / 读字幕」两档且没在采集时补一句提醒（无 / 关读字幕不补）。
- 模式播报四句钉干练档；「仅听」那句砍成「现在只开了听觉」（原句太长、语速被拖慢）。
- `speakScope=notify` 的显示名改成「固定句提示」：这一档现在装的是全部固定句，不只是新消息；
  值不变，旧配置不用改。
- 新增 `docs/固定句.md`（公共固定句模板）：代码里每一条固定句都必须原样出现在文档里，
  `test/canned-lines.test.mjs` 守文案漂移；文档只收产品句，私有句走使用者配置。

### Added — 重启前后的语音

- 排上重启时三句轮换（跨重启不连说同一句），回来三句轮换；窗里那条排队提示写明谁排的、
  是不是本会话、回执进谁。
- 不是自己发起的重启（窗按钮 / 别的会话排的队）：开头一句「嗯？DSH在重启？」替代告别句，
  回来「看来重启成功了。」。
- 并发排队只留一条、只重启一次；第二个会话拿到的话说清回执不进它。
- 回执分两种：窗发起的重启不继承上一份会话；带「继续刚才没做完的事」的回执只投发起会话。
- 两条窗播 wav（告别 / 旁观开头）也受朗读范围「关」控制；`restartBye` 为空 / `null` 时两条一起关。

### Added — 设置卡

- 声音列表补「自定义」档：切走时记住原适配器路径（`customAdapter`），切回能回到原路径。
- 「声音与朗读」加音量滑条（0–100）：写 `see-now.json` 的 `volume`；Breeze 适配器每句热读
  （`ffplay -volume`），窗播的两条重启 wav 在播放前缩 16-bit PCM；`0` = 静音，松手落盘。
  edge / DeepSeek / SAPI 三档还没接 `volume`。

### Fixed

- 反应档念拟声词会像唱歌，告别句固定用干练档。
- 改完 `src/` 没跑 `install-dev` 就重启，跑的还是旧副本 —— 加副本同步闸
  （`check-restart.py` 第一条），`AGENTS.md` 写清「先同步再重启」。
- 发版核文档扩到三份：`README.md`、`src/tool-spec.js`、`docs/固定句.md`。

## [0.1.1-more.59] - 2026-12-04

### Added — 重启时的告别：窗在宿主死后接住声音

- 以前 DSH 一重启，正在念的那句跟着宿主进程树一起被切掉，听起来是硬断在半句。
- 现在宿主活着时按**当前声音档**把重启告别那一句（默认「Uh hum，我等 dsh 重启好了再说」）
  预渲染成 `~/.dsh/see-now/restart-bye.wav`；窗在杀完旧进程、新进程还没起来的那几秒用它自己的
  进程播（`winsound`）—— 不依赖 DSH 活着，音色跟当前档一致。
- 拟声词用英文 `Uh hum` 而不是「咳咳」：中文「咳」是多音字（ké 咳嗽 / hāi 叹词），引擎没有
  上下文时读成叹词，听感像「嘿嘿」；最初写 `A hum`，SAPI 把词首的 A 读成字母，换成 `Uh`
  后 edge / SAPI 都读成半开口的「啊」，音色也不跳。
- 适配器新增**可选**能力 `render(text, {out})`：内置三个都实现（edge 合成后转 PCM wav、
  SAPI 直接 `SetOutputToWaveFile`、DeepSeek 调一次接口转 PCM）。不实现的适配器静默降级，
  正常朗读不受影响。
- 缓存按「适配器 + `tts.json` 摘要 + `options` + 台词 + 缓存版本」失效；`see-now.json` 的
  `restartBye` 可改台词，`null` / 空串关掉播报。`status` 多一行「重启播报」。
- 重启编排：`perform_restart` 在旧进程真的退掉之后调一次 `speak`，失败只记日志，不挡重启。

### Fixed — 切声音档后，重启播报的 wav 还停在上一档

- 缓存按指纹失效，但刷新点只在「宿主启动 / 回复朗读」；切档是窗写 `voice.json`，宿主没有
  文件监视，于是「切完档马上点重启」会播上一档的声音（2026-12-04 实报）。
- 现在宿主每 2 秒比对一次指纹，工具入口（`see_now`）也顺手刷一次；
- 窗在杀宿主前还会等缓存跟上当前档（最多 8 秒，通常 2–4 秒），所以切完档立刻重启也播新档。

### Fixed — 情绪前缀不再污染下一句（edge 适配器）

- `【急】` / `【柔】` 原来改的是 `attach` 内一个共享的 emphasis 对象，带前缀那句改完之后，
  下一句没有前缀也沿用快语速。现在每句从 `options` 重新算（`emphasisFor()`），只影响自己那句。

## [0.1.1-more.58] - 2026-12-04

### Changed — 关窗后那一档改叫「留耳·会回来」

- `rise` 的中文从「可抬头」改成「留耳·会回来」（设置卡、`status`、README 同改）。
  「抬头」在另一处指的是**黑听抬头**（听到值得抬眼的内容才取一帧）—— 同一个词指两件事，
  而这一档真正说的只是「窗回不回来」：它和 `ears` 的画面、听觉、循环完全一样。
- 四档表下补一句，把这两件事分开写。

### Fixed — 设置卡那行说明超栏被截断

- 「留耳」那档的说明右缘到 947（列边界 914），实机截在「不开窗」中间；两句说明各缩到栏内
  （827 / 807）。
- 守卫 `scripts/check-settings-card.py` 原来只按默认值 `stop` 画一遍，`ears` / `rise` 两行
  从来没被量过；现在四档各画一遍（`test_close_mode_rows`），越界即红。

### Fixed — 开窗不再往 %TEMP% 落地脚本

- 计划任务的动作原来是 `%TEMP%\dsh-see-window-launch.cmd`：每次开窗闪一下**看得见的**
  `cmd.exe` 控制台，且 360 报「有风险程序正准备运行」并默认阻止 —— 窗直接起不来
  （任务 `Last Result=1`）。
- 现在动作就是 `pythonw "…window.py" --env-file "…\see-now\wl.json"`：环境走一份 JSON
  （数据文件，不是可执行物），临时目录里不再出现任何脚本。实测：开窗时新出现的可见窗口
  只有窗自己，控制台 0 个；把安全软件的开发者模式（会加信任）关掉也不再被拦。
- `schtasks /tr` 有 261 字符硬上限（超了报 `cannot be more than 261 character(s)`）；
  超了退回不带 `--env-file`，`window.py` 按 `<DSH_HOME or ~/.dsh>/see-now` 推缓存目录。

### Changed — README 开场交回上游

- 删掉与 `dsh-see-now` 逐句重合的三块（定时截图对比表、机制段、场景表），改讲本仓自己的
  取舍：画面按张计价 → 默认只听、抬头才取一帧；上游的「有多省」用链接指过去。

## [0.1.1-more.57] - 2026-12-04

### Fixed — 开窗改走计划任务：既在 Job 外，又保得住 High

- `.56` 用 explorer 拉窗：出了 Job，但 explorer 那条链给的是 **Medium**，而 DSH 是 **High** ——
  重启时 `taskkill` 被拒（`restart.log` 里「拒绝访问」）；`CREATE_BREAKAWAY_FROM_JOB` 实测也被拒
  （code=5），断不开 Job。
- 改成 `schtasks /create … /rl HIGHEST` + `/run` 起窗：任务跑在服务进程里（不在 Electron 的
  Job 里）、在用户会话里（窗看得见）、拿得到 High（杀得动 DSH）。探活仍等窗自己写的 pid
  文件（最多 6 秒）；`.cmd` 只能 ASCII，过不了退回直连 spawn；`DSH_SEE_WINDOW_DIRECT=1`
  可强制直连（测试 / 排障）。

## [0.1.1-more.56] - 2026-12-04

### Fixed — 开窗落在 DSH 的 Job 里，重启时窗跟着被收掉

- 从 DSH 里直接 spawn 的窗继承 Electron 的 Job：DSH 重启一杀 app，Job 一关就把窗一起收掉，
  重启停在 `restart.log` 的「结论：可以重启」（没有「关旧进程」/「spawn」两行），只能人手动重启
  （2026-12-04 实报一次）。
- Windows 上开窗改走 `explorer.exe` → wscript → 一次性 `.cmd`（set `DSH_*` 环境 + 起 pythonw）：
  explorer 不在 Job 里，新窗 `NO_JOB`，跨得过重启。拿不到子进程句柄，探活改成等窗自己写的
  pid 文件（最多 6 秒）；`.cmd` / `.vbs` 只能 ASCII，路径或环境值里出现非 ASCII、引号、`%`
  就退回直连 spawn。`DSH_SEE_WINDOW_DIRECT=1` 可强制直连（测试 / 排障）。

## [0.1.1-more.55] - 2026-12-04

### Fixed — 卡上换成 DeepSeek，回复朗读还是 edge 在念

- 声音重挂只发生在工具入口（启动 / 检查按钮 / `execute`）；回复朗读不经过工具入口，所以
  切完声音、在下一轮工具调用之前，普通回复仍用旧适配器念（2026-12-04 实报：02:14 切成
  DeepSeek，02:15 那条回复还是 edge 在念）。
- `speakAssistantReply` 念之前先 `syncProviderCredential()` + `ensureConfiguredVoice()`，
  和切档播报、「检查当前选项是否生效」同一条做法。

## [0.1.1-more.54] - 2026-12-04

### Changed — 付费音色也能用「精炼」

- 以前 `full` = 念全文，DeepSeek 官方音色按字符计费，所以设置卡把这一档置灰「需免费声音」、
  切到 DeepSeek 时还会把 `speakScope=full` 自动落成 `reaction`（实际只念前 200 字）。
- 现在 `full` = 精炼：实际送出去的是精炼稿（通常比全文短），付费音色下反而更省，所以放开 ——
  置灰和自动降级都去掉，`status` 与【检查当前选项是否生效】也不再报「付费音色下降级」。
- 边界：挑不出更短的照念原文，那一句按全文计费。

## [0.1.1-more.53] - 2026-12-04

### Changed — 一条消息里能标两处重读

- `〔…〕` / `【…】` 以前每条只认第一处，第二处会连同括号留在正文里被念出来。现在 SAPI 支持
  任意多段；edge-tts 支持两段（引擎一次只认 2 段 `<prosody>`：两处重读时普通文字按默认语速念，
  不再快 10%）。第三处起按普通念，标记照旧剥掉。
- 「精炼」末尾那句改成两处重读：「【详情】请看我发的【原文】」—— 原先整句包在 `【…】` 里，
  会被念成整句重读（比正文慢一档、高一点）。
- 「仅听」的模式播报恢复成两处重读：「现在只开了【听觉】，会【黑听抬头】」。

## [0.1.1-more.52] - 2026-12-04

### Changed — 模式播报的重读落在关键词上

- 四句播报不再整句重读，只圈关键词：「现在是【视听】都开着」「现在只开了【视觉】」
  「现在只开了【听觉，会黑听抬头】」「现在全部感官【关闭】了」。整句包在 `【…】` 里
  会按重读段念（比正文慢一档、高一点、响一点），和正文差得太明显。
- 「仅听」那句原本想标两段（听觉 / 黑听抬头），但这套语音标记**每条只认一段重读**
  （edge / SAPI 的合成都只取第一个标记，第二段的 `【】` 会被当正文念出来），
  所以合成一段 —— 两个词都在重读里，中间那个「，会」也一起重读。

## [0.1.1-more.51] - 2026-12-04

### Fixed — 换了「声音」再切档，播报用的还是旧嗓子

- 声音重挂平时只发生在"下一次工具调用"（启动 / 检查按钮 / 工具入口三处）；切感官模式是从
  宿主的 1.5 秒 `modeWatcher` 进来的，不经过工具入口 —— 所以把「声音」从 edge-tts 换成 SAPI
  再点一档，播报还是旧适配器在念。现在播报前先按 `voice.json` 重挂一次
  （和「检查当前选项是否生效」那颗按钮同一套做法）。

## [0.1.1-more.50] - 2026-12-04

### Added — 切感官模式时用声音说一遍当前档

- 朗读范围不是「关」时，切到某一档会用声音播报当前状态：「现在是视听都开着」/「现在只开了视觉」/
  「现在只开了听觉，会黑听抬头」/「现在全部感官关闭了」。设置卡上点「感官模式」、
  `see_now({mode})`、`action:"listen"` 都会念；`speakScope` 为 `off` 时不念。
  只出声、不写气泡。
- 模型自己 `watch` / `stop` 引起的观感变化不播报 —— 那是采集动作，不是选档。
- 设置卡「点击选项即可变更当前感官模式」下面加了一行说明：朗读范围不是「关」时，
  每次切换都会语音提示当前模式（单行排不进 456px 的栏，断成两行）。

## [0.1.1-more.49] - 2026-12-04

### Changed — 设置卡收起时只显示「精炼」

- 「朗读范围」收起那一行的显示名去掉括号说明，只显示「精炼」；「（可指定朗读某轮发言全文）」
  只在点开的列表里出现。收起行是右对齐的单行字，长名字会一路顶到左边的「朗读范围」。
  展开列表里的档名不变，配置值仍是 `full`。

## [0.1.1-more.48] - 2026-12-03

### Changed —「全文」改名「精炼」：按内容挑着念

- 朗读范围的 `full` 档显示名改成「精炼（可指定朗读某轮发言全文）」（值仍是 `full`，老配置不用改）。
  长回复不再整条念：只念开头、判断 / 更正 / 建议、你要定的提问，末尾补「详情请看我发的原文」；
  证据、代码、数据细节不念。门槛 `speakCondenseAt`（默认 240 字，**热读**）：短于它照念原文；
  挑不出更短的就照念原文。
- 新增 `see_now({action:"repeat", rounds})`：重读最近一条**被精炼掉**的长文全文。用户说
  「把前面的话全部读出来 / 我现在不方便看原文」时用；`rounds: 1` = 最近一条被精炼的。
  它排在回合结束再念，先让助手自己的确认出声。

### Changed — 入口按钮会把被压住的窗叫到前面

- 悬浮窗本来就在、但关着「保持置顶」被别的窗口压住时，点标题栏左上角那颗「see-now」入口会把
  窗顶到普通窗口最前面一次（`watch-window.json` 的 `raiseAt` → 窗口先 `HWND_TOPMOST` 再
  `HWND_NOTOPMOST`，不抢焦点）。**不改「保持置顶」开关**：它只做这一次，不变成常驻置顶。

### Fixed — 长文朗读期间来的新消息不再被丢掉

- 四个声音适配器（edge-tts / SAPI / DeepSeek / macOS say）以前在「正在念」时把新消息直接
  标成 `skipped` 丢掉：一条长文念到一半，这期间来的回复永远不补，只有等下一条新消息才重新出声。
  现在改成最多排 2 条、念完自动接上；再多才丢最旧的并发 `skipped`。

## [0.1.1-more.47] - 2026-11-30

### Added — 设置页：指针开关 + 横向两栏

- 「指针」（`pointer.enabled`，默认关）进【本插件设置】：和「屏幕读取」同一类安全闸，点开即生效
  （宿主 `pointerEnabled()` 每次调用现读 `see-now.json`，不用重启）；以前只能手改 JSON。
- 设置卡从单列 456×1442 改成两栏 **928×826**：左「看」（感官模式 / 预设 / 声音与朗读 / 节奏与画质），
  右「开关 / 维护」。1080p 上不再把底部「检查 / 重启」顶出屏幕；卡片仍可拖、位置跨打开记着。
- 小标题改成 12 号加粗冷蓝（原来和选项下面的说明文字同为 10 号灰，看不出层级）。

### Changed — 圆角与看图窗统一

- 设置卡和五个弹窗（清理确认 / 删除 / 重命名 / 右键菜单 / 隐藏确认）统一改成「KEY 底色 +
  `-transparentcolor`」抠角：压在浅色窗口上四角不再露黑方块。
- 看图窗改成同一套圆角面板 + 1px 边 + 10px 内衬（照片不裁角）；顶栏文件名 18 加粗、尺寸 11 灰、
  左边距 24；`100%` 改成常驻胶囊并显示当前缩放（点它回 100%）；五颗按钮加 hover 胶囊 +
  悬浮说明（100% → 回到 100%、下载 → 保存图片…）。
- 看图窗收起条只留 **▾ 展开 / □ 铺满 / ✕ 关闭**（方向跟主窗标题栏一致：正常态 ▴ 收起、
  收起态 ▾ 展开）；按住条可拖，点一下不移动什么都不做；铺满从条直接进全屏，再点回窗口。

### Fixed

- 看图窗的悬浮说明第一版绑在 `<B1-Motion>`（按住拖动才触发）上，真机划过永远不出现；
  改绑 `<Motion>`，并加源码守卫。
- 「关联变更」输入行展开时，标题栏 ✕ 只收输入行、不关窗；现在 ✕ 直接关整窗（先把输入行的
  高度收回去再存 geometry，别把加高后的窗高记下来）。
- **Esc 不再关悬浮窗**：只清气泡选区 / 关看图窗 / 收输入行；输入框里的 Esc 收完输入行
  还把焦点交回主窗。
- `see_now` 的 schema 预算 7,500 → **9,000** 字符（当前实测 7,151）。懒注入 / 拆工具 /
  注册期开关三条路都算过账，收益都是 ¥1 量级，理由与数字在 `docs/决策记录.md`。

### Performance

- 回顾窗 / 历史的 `chat.jsonl` 改成增量读：追加只读新的一截，不再整份重解析（98dfa29）。

## [0.1.1-more.46] - 2026-11-27

### Fixed — 浮窗不再「悄悄不收消息」

- `ChatFeed.poll()` 原来拿字节位置去**文本模式** `seek`。删除 / 重命名会话、自动清理都会把
  `chat.jsonl` 用 `os.replace` 整份重写，旧位置落到新文件里可能正好是一个多字节字符的中间 →
  `UnicodeDecodeError`（日志里是 `0x8b`），而读位置没推进 → **之后的每一次轮询都撞同一个
  位置，一直卡到窗重启**。现象是浮窗不再显示新消息，不报错、不提示。
- 现在认文件索引（`st_dev` / `st_ino`，`os.replace` 必然换索引）→ 变了就整份重读；增量读只在
  最后一个换行处推进，半行留给下一次。顺带修掉「读到半行 → `parse()` 认不出 → 读位置已经
  越过它 → 那条消息永久丢失」。
- 验收：`scripts/check-feed-poll.py` 17 条（切在多字节字符中间不抛且位置不动 / 补完只出现
  一次 / 整份重写不抛且整份读进来 / 重写之后还能继续收 / 清短重读），由
  `test/feed-poll.test.mjs` 拉进 `node --test`。

### Changed — 窗口里那几段纯算术搬出了窗口类

- `window_math.py`：`clamp_into` / `place_dialog` / `wheel_scroll`。「水平居中 + 竖向 1/3 +
  夹进虚拟桌面」原来一字不差抄了四份（清理确认卡、删除会话、重命名、隐藏气泡），设置卡、
  看图窗各一份变体，滚轮再一份 —— 改一处忘另一处就是 `.45` 前后那两次假红的同型问题。
- `chat_index.py`：`chat.jsonl` 的「行 → 条目 → 会话聚合」，原来有两份解析（`_chat_entries`
  与 `_history_entries`）；`_history_entries` 还逐行 `stat`，4000 行就是 4000 次。
- **外部行为不变**：验收方式是等价性 —— 两个 check 脚本把抽取前的公式与循环原样抄成参照
  实现逐组对比（含副屏在左边的负坐标、比桌面还大的卡片），并各带一条静态守卫防抄回去。

### Added — `scripts/release.mjs`：发版第 4–6 步脚本化

- 默认 dry-run，`--go` 才动；版本号白名单（`0.1.1-more.N`）、remote / 分支白名单、一份带
  期限的本地授权文件（`~/.dsh/see-now-release.json`，缺 / 过期 / 日期打错都拒绝）；任何一步
  非零就停、不重试，push 与 Release 之后各回读一次。它**不改**版本号、不写 CHANGELOG 正文。

### Fixed — `selftest-ui.py` 认主窗不再靠面积 / 标题

- 设置卡能比主窗还高（实测 560x1374 vs 590x935），按面积挑会把整份检查做到那张卡上；Tk 给
  所有 Toplevel 同一个 `WM_NAME`（`overrideredirect` 下看不见），按标题数实例会把开着的弹窗
  数成第二个主窗 —— 开着卡片跑 selftest 就是 `single-instance` 假红。
- 改用 `GW_OWNER`（主窗没有属主，弹窗都有）。干净态与「开着设置卡 + 确认卡」两个场景都
  9 passed / 0 failed。

## [0.1.1-more.45] - 2026-11-27

### Fixed — 已经开着的弹窗也跟随「保持置顶」

- `.44` 的已知边界收掉：弹窗的 topmost 位原来只在创建那一刻定一次，于是「先开确认框 /
  回顾窗、再去设置页关掉置顶」之后，那张框还留在 topmost 带里，而且再没有代码会去撤它
  （`_pin_topmost` 关着时只是不再排下一拍）。现在 8 个弹窗在 `_dialogs_topmost()` 里登记进
  活弹窗表，开关翻面时 `_follow_dialogs_topmost()` 一起改档：关 → 当场退出 topmost 带；
  开 → 进带并补一条 400ms 的顶置链。
- 两个入口都走这条：设置页那一行（`_apply_topmost`）、手改 `see-now.json` 之后的看门狗
  （`_keep_on_top`），换哪个入口翻面都跟得上。
- 补链要防重复：`_pin_topmost` 是自续的匿名链，现在窗口上挂 `_see_now_pin`，重复翻面不会
  叠出第二条链。

### Fixed — 设置卡的位置关掉再开还在（记相对悬浮窗的偏移）

- 拖过的位置现在记进 `~/.dsh/see-now.json` 的 `settingsCardOffset`，存的是**设置卡相对
  悬浮窗左上角的偏移**（不是屏幕绝对坐标）：下次打开按悬浮窗当前位置还原，窗口挪到别的
  显示器时卡片跟着保持同一个相对位置。
- 松手时写的是**夹过**的那一对（拖出屏幕会被拉回虚拟桌面内），读回时再按当次卡片尺寸夹一次
  （展开声音 / 朗读范围会让卡片变高）。
- 删掉这一项就回到默认位置（跟着主窗、中间偏上）。
- 写盘撞上「文件正被读 / 被扫」（Windows 的 `os.replace` 会抛 `PermissionError`）时重试两次，
  不再静默丢一次设置。

### Changed — 回顾列表滚动不再每格重读 chat.jsonl

- 「记录列表滚起来卡手」的根因不是画得慢：每滚一格整页重画，而重画前要把 `chat.jsonl`
  （真机 1.7 MB / 2236 行）整份解析**两遍**（`_history_sessions` + `_chat_sessions`），各 47 ms。
  现在解析按文件 mtime/size 缓存，一格滚动的解析账从 ~94 ms 降到 ~4 ms。
- 滚轮按 `e.delta` 的大小换算（120 = 一格 70px），精密触控板的小 delta 不再被当成一整格；
  余量累加，撞到边界丢弃。
- 快速滚动的多个事件合并成 12 ms 内一次重画，不再排队堆积。

### Changed — 生成链的守卫说真话（不影响装出来的行为）

- `npm run check:window` 以前在开发机上拿 `window.py` 跟自己比（`~/.dsh/see-window.json`
  的 `script` 就指向本仓文件），永远报「一致」。现在按路径排除自指：没有可比的上游时
  **exit 2「无法判断」**，不再把「不知道」报成通过。
- `window.py` 文件头那句「请勿手改（要改请改上游）」改成本仓已分叉、改这里并提交 ——
  那句和本仓的实际纪律（`docs/决策记录.md`「不跑 `npm run sync:window`」）相反。

### 验收

- `node --test` **538 pass / 0 fail / 0 skip**（新增 `test/history-scroll.test.mjs`、
  `test/sync-window.test.mjs`；版本 / 插件名 / CHANGELOG 三条守卫过）。
- `scripts/check-history-scroll.py`：按**读文件次数**验（不按计时）—— 连问四次 `chat.jsonl`
  只许读一次、追加会话后缓存必须失效、滚轮换算 / 余量 / 边界、五连滚只排一次重画。
- `scripts/check-topmost-toggle.py`：新增「已开弹窗跟着翻面」—— 关 → 退带、开 → 只补一条链、
  手改配置也跟、窗口销毁后自动出表；源码守卫钉住两个入口都要调。
- `scripts/check-settings-card.py`：新增 `settingsCardOffset`（含「主窗挪到 (1000,300) 后卡片
  落在 (1600,500)」这条专治绝对坐标）与写盘重试。
- 真机（4K / 150%）：已开弹窗跟随开关、设置卡位置跨打开、滚动都实测过；
  `selftest-ui.py` **9 passed / 0 failed / 5 skipped**。

## [0.1.1-more.44] - 2026-11-27

### Added — 设置页「保持置顶」开关

- 【本插件设置】多一行「保持置顶」（开 / 关，**默认开**，和加这个开关之前完全一样）：
  关掉后悬浮窗就是普通窗口，别的窗口能压上来，不必再靠「折叠」腾地方；折叠条、关窗后再显示、
  引用后回主窗也都按这个值走，不会被重新焊回最前。
- **点完即时生效**：设置页那一行直接改窗自己的 topmost 属性（`_apply_topmost`）；手改
  `~/.dsh/see-now.json` 的 `keepOnTop` 由看门狗每 800ms 现读（`_settings_cached()` 按
  文件 mtime/size 缓存，不反复解析），两拍内跟上。
- 只认真正的布尔：写成 `"false"` / `0` / `null` 按默认（开）处理（同 `collapsedBubble`），
  不让窗静默变成不置顶 —— 那看起来像「窗丢了」。
- 宿主不报这件事：`status` 的窗口行没有它（宿主读不到窗里的实时值，写出来只是配置文件
  的回声，同 `.37` 的理由）；设置页那一行自己显示当前档。
- 设置页、回顾窗、图查看器、确认框、右键菜单这些弹窗也跟着这个开关：关掉后它们退出 topmost
  带（别的应用能盖住），但仍是主窗的 owned window —— 点悬浮窗不会把它们压住。细节见下一条。
- `scripts/selftest-ui.py` 的顶置位检查改成跟 `keepOnTop` 走：开着必须在 topmost 带，
  关着必须不在；关着时「被别的窗口压住」从 WARN 降成 PASS、命中测试降成 WARN
  （那一刻验不了，不是失败）。`dialogs-topmost` 把主窗自己排除（它由第 1 条管）。

### Fixed — 弹窗不再一律无条件置顶

- 8 个弹窗（设置卡 / 回顾窗 / 图查看器 / 清理·删除·重命名·关窗确认 / 右键菜单）统一走
  `_dialogs_topmost()`：置顶开着时照旧进 topmost 带；关着时退出，别的应用能盖住它。
- 每个弹窗同时设成主窗的 **owned window**（Win32 `GWLP_HWNDPARENT`）：关掉置顶后点悬浮窗
  不会把弹窗压住。**没用 Tk 的 `transient`** —— 实测它对 `overrideredirect` 的窗不设 owner
  （`GetWindow(GW_OWNER)=0`），而且 master 没映射时会压着窗口不 map。
- 确认框的 400ms 硬顶（`_pin_topmost` / `_force_topmost`）在关掉置顶时停手。
- 已知边界：已经开着的弹窗不会因为当场切开关而改档（设置卡自己例外，`_apply_topmost` 同步它）。

### Fixed — 设置卡改选项时不再弹回原位

- 设置卡一直能拖，但**每改一个选项就跳回默认位置**（`_settings_paint` 每次重画都按主窗位置
  重算 x/y，拖动结果没被记住）。现在位置记在 `st["pos"]`：拖过就按它放，只有没拖过才用默认；
  卡片变高（展开声音 / 朗读范围）只改尺寸、左上角不动。
- 位置只在这一次打开里有效（关掉再开回到默认、跟着主窗）；松手时把卡片夹回虚拟桌面 ——
  位置会被记住，拖出屏幕就再也点不到，以前靠「改选项回默认」兜住的那条路没有了。

### 验收

- `node --test` **534 pass / 0 fail / 0 skip**（新增 `test/topmost-toggle.test.mjs`、
  `test/settings-card.test.mjs`；版本 / 插件名 / CHANGELOG 三条守卫过）。
- `scripts/check-topmost-toggle.py`：默认开 / `false` 才关 / 类型写错回默认 / 看门狗只撤一次顶 /
  折叠与隐藏不抢 / 点一下写盘并当场生效 / 重新显示关着时只 lift / 设置卡跟随 / 源码守卫
  （只有看门狗能硬写 `topmost=True`；弹窗一律走 `_dialogs_topmost`）。
- `scripts/check-settings-card.py`：离屏画设置卡（456px 最窄档无文字越界）+ 拖动→重画→变高→
  拖出屏幕夹回 + **真 Win32 的 owner / `WS_EX_TOPMOST` 检查**（`keepOnTop` 开 / 关两档）。
- 真机（4K / 150%）：`keepOnTop` 开 / `false` / 删键恢复三态，`ex` 在
  `0x00080088` ↔ `0x00080080` 之间；`selftest-ui.py` **9 passed / 0 failed / 5 skipped**。
- 真机实测：关掉置顶后设置卡 / 回顾窗能被 DSH 主窗盖住，但仍压在悬浮窗上面；拖走设置卡后
  改选项不再弹回（截图三张）。

## [0.1.1-more.43] - 2026-11-27

### Added — 字幕条带图认字幕框

- `preset:"subtitle"` 出的长条图现在跟着 `text.region` 走：框过字幕行（`action:"region", for:"text"`）
  就按框裁、左右不再让边，**窗口化播放**也能出对图；不设框、窗口源、文件源的行为一字不变。
  起因是那条图原本只取屏幕底部 16%，窗口化播放时字幕在窗口里、屏幕上那条是桌面。
- 换算复用 `rectFromRegion()`（不另写一份）；框在帧内太矮（< 16px）或算不出时**退回底部 16%**，
  并在图注写明原因（不静默）。schema 的 `preset` 描述同步加了一句。
- 单测 `test/band-region.test.mjs` 4 条：954×158 的框 / 默认带 / 太矮兜底 / 框坏兜底。

### Changed — 文档收紧（内容没删，只换位置）

- README 29055 → 28342 字符：机制细节搬进 `docs/机制.md`（pointer 三种 `wait`、crop 定位顺序），
  决策理由搬进 `docs/决策记录.md`（「节奏跟随上一句」）；新增「功能概览」一节，
  一句话一个功能、覆盖全部 13 个 `action`。
- `see_now` 的 schema 7476 → 7151 字符（预算 7500），压的是重复从句，枚举 / 默认值 / 行为约束一条没少。

## [0.1.1-more.42] - 2026-11-27

### Added — 读字幕可以只框「字幕那一行」，不再要求全屏

- 新增 `see_now({action:"region", for:"text"})`：拖一下只框字幕那一行，之后 OCR 只读那块里的字。
  **`watch` 抓哪块完全不受影响**（采集区域还是 `region.json`，两条路互不牵连 —— 这正是当年
  `subs-band.json` 那条提醒）。窗口化播放的视频也能读，不必最大化。
- 配置存在 `~/.dsh/see-now.json` 的 `text.region`：主屏物理像素 + 取框那一刻的屏幕尺寸
  （`{x,y,w,h,sw,sh}`）。换算走 `fx = x / sw` —— 采集是「整屏 scale 到画布、不裁不补」，
  所以比例是线性的。**只对整屏采集生效**：`region` 模式本来就不喂帧，抓窗口 / 文件时按底部条带读。
- 不框的时候行为一字不变：整屏底部 20%（`text.band`）。优先级 `text.region` > `text.band`；
  框写坏了（越界 / 缺 `sw|sh` / 小于 8px）记一条 warn 并退回条带。
- **热更**：框完下一帧生效，不用重开 DSH（`text.region` 由 1.5 秒轮询同步进文字流）。
- **字幕框那一路是单独的原生采集**：由一路 `gdigrab` 只抓这块、按原尺寸喂文字流（5 fps 供帧，
  实际抽帧仍按 `text.fps`），**不从 `watch` 的帧里裁**。原因很实在：4K 屏 + `low` 档的帧只有
  798 宽，350×360 的框裁出来只剩 **73×75**（字高 5px），OCR 一帧都读不出 —— 真机实测侧车收到的
  就是 `--w 73 --h 75`，`status` 只报「入流 0」，不报错。尺寸上限 1600，超大框等比缩。
- `status` 的「屏幕文字」行现在会说清楚：`字幕框 x,y w×h（主屏 sw×sh）` / `条带 x–y%` /
  **`没在读：region 模式不读字幕`**（以前设了 region 仍显示条带比例，看起来在读、其实没字）。

### 注意

- 工具 schema 加了 `for` 参数（只能填 `text`），预算从 7499 / 7500 起步 —— 同笔从 `region` /
  `window` / `source` / `preset` / `task` 五段里删掉等量长文（`test/tool-spec.test.mjs` 守住 7500）。
- 字幕框记的是**取框时的屏幕尺寸**：之后改分辨率 / 缩放会偏，重框一次；`status` 会把框和主屏尺寸打出来。
- `preset:"subtitle"`（出长条图那条路）这次没动。

### 验收

- `node --test` 526 全过（新增 `test/text-region.test.mjs` 11 条：换算 / 越界夹取 / 优先级 /
  配置坏值 / 只写 `text.region` 不碰 `region.json` / 文字流送框尺寸像素 / `setIntake` 不喂帧 /
  `status` 四种说法 / schema 预算）。
- 假 ctx 跑路由：`for:"screen"` 被拒（`bad-for`）；`for:"text", region:"off"` 真的删掉 `text.region`
  且保留 `text.fps`；随后 `status` 回到「条带 80–100%」。
- 真机（4K / 150% 缩放，**窗口化**的 DSH 窗口、没最大化）：拖框 (1580,630) 350×360 →
  `status` 是 `读数中 · 字幕框 1580,630 350×360（主屏 3840×2160） · 入流 6 / 已送 OCR 10 帧`，
  侧车命令行 `--w 350 --h 360 --canvas-h 720`；`watch` 的结果里带回 6 行 OCR 文本（正是框内那几行，
  框边切掉的字没有）。清框后回到「条带 80–100%」，`text.region` 从配置里消失。

## [0.1.1-more.41] - 2026-11-27

### Added — 图库自动省略：历史里的截图涨到 300 张就省到 100 张

- 移植上游 `0.1.5` 的「会话里的截图不再无限累积」（`offload.js` 的计划与触发）+ `0.2.9` 的
  「省略只落在交付的那个会话上、节流按会话记」两条修复：会话历史里的截图（`tool/result` 里那些）
  涨到 `imageTrigger`（默认 300）时，一次性把更早的省到只剩 `imageKeep`（默认 100）张。
  被省的图换成一段占位文本，**不再进请求、磁盘上那份也可以删**，会话照常继续。
- **两个数都只走 `~/.dsh/see-now.json`**，不做 `action:"offload"` 的调用级入口（工具 schema
  顶在硬预算上；「图留多少」是全局旋钮，不是「这次要看什么」）。`imageTrigger: 0` 关掉整件事；
  `imageKeep` 必须小于 `imageTrigger` —— 写反了记一条 warn、**不省略**，`status` 照实说出来。
- **攒批的理由**：省略要往会话日志追加事件，历史一改前缀缓存就从第一条被省的消息起全量重算。
  只留 `imageKeep`（一超就省）等于每出一张图改一次历史，省下的 token 不够付重算的钱。
- **交付后隔 30 秒、按会话各记时间戳**（照上游）：重放整份日志要几十到几百毫秒，
  不能挡在交付路径上；会话 id 在交付那一刻同步定下来（`run.agent.id`），不在定时器里现取。
- `status` 多一行「图库：本次采集出 N 张 · 省略：涨到 300 张省到 100 张」；关着 / 配置写反 /
  上次失败都在这一行里说。**宿主没有 `image/offload` 这个能力时只报数、不省略、不报错**
  （试一次被拒之后永久退化，不再反复撞）。

### Added — 回顾列表的自动清理可以选 3 / 7 / 14 / 30 天

- 列表底部那行的勾选框还是开关；**「超过 N 天」那截点开是档位菜单**（3 / 7 / 14 / 30，
  当前档标出来），默认仍是 **30** —— 不常用的人几周才翻一次，3 天就把仅有的痕迹删了。
- **从长改到短、且按新档真的会删**时先弹确认：「现在会删掉 N 条记录（删前整份备份到 trash/）」。
  条数先数一遍、不真删；口径和 `_run_cleanup` 一致（坏行、没有 `at` 的行不算）。
  取消 → 档位与开关都不动；改长、关着开关时改档、删不到东西 —— 都不弹。
- 确认后立刻按新档跑一次，不等下一拍；历史列表的分组计数是每次从 `chat.jsonl` 现算的，
  跟着一起缩，不会出现「N 条」对不上的情况。

### 注意

- 省略是**改动会话历史**：第一次省完那一轮的前缀缓存全量重算（这是攒批要压的东西），之后照常命中。
- 已经省略的图不会自己回来（占位文本里留了附件路径）；`status` 只报「本次采集」出了几张，
  不假装知道整个会话里一共多少张。

### Fixed — 清理确认卡被主窗盖住（真机第一版就这么撞上的）

- 主窗的 topmost 看门狗每 800ms 用 `SetWindowPos` 顶一次（游戏 / 截图工具也是 topmost 窗口），
  而新卡既没登记进 `_dialog_alive()`、也没自己顶回来 —— 卡确实弹出来了（枚举窗口能看到、
  按 Esc 也能关），但整张被主窗盖住，用户只会觉得「点了没反应」。修法：`_cleanup_dlg` 进
  `_dialog_alive()`（看门狗让路）+ 弹卡后 `_pin_topmost(win)`（和重命名 / 删除框同一套）。
  `scripts/check-cleanup-tiers.py` 补了一条守卫（看门狗认得它、卡自己会顶）。
- **窗口进程跨 DSH 重启常驻**：换了 `window.py` 只重启 DSH 不够，得把窗进程也重启
  （窗是 detached 起的，DSH 重启它还在跑旧代码）。

### 验收

- `node --test` 515 全过（新增 `test/offload.test.mjs` 30 条：计划算法 / 触发线 / 宿主同一种数法 /
  调度器节流 / 缺能力退化 / `status` 行 / 配置层）。
- `python scripts/check-cleanup-tiers.py` 全过（无 Tk：分档集合 / 计数口径 / 确认时机 /
  热区顺序 / 菜单项 / topmost 两道守卫）。
- 真机（`install-dev` 后重启到本版，宿主 96200 → 100932，22 秒）：
  - `status` 多出「图库：本次采集出 2 张 · 省略：涨到 2 张省到 1 张」（临时把阈值调成 2 / 1）。
    两次 `watch` 之后会话日志里出现一条 `image/offload`：
    `targets=[{seq:1240,imageIndexes:[0]}]` —— 省掉的是旧那张、最新一张留着
    （解压 `session.v4.jsonl.zstd` 数出来的：`surface 节点=441，image/offload 事件=1，已标记 1 张`）。
  - 阈值从 2 / 1 改回 300 / 100 后**不用重启**，下一次检查就按新数走（配置是热读的）；测完已把两个键删掉。
  - 窗口：重启窗进程后「超过 30 天」变蓝并带下划线，点开是「3 天 / 7 天 / 14 天 / 30 天（当前）」；
    开关关着时选 3 天直接写盘；开关开着时选 3 天弹卡「现在会删掉 3 天前的 1448 条记录」，
    取消后 `cleanup.json` 一个字节没动。测完恢复成 `{"enabled": false, "days": 30}`。

## [0.1.1-more.40] - 2026-11-27

### Added — 档位阈值表可选：`tierCurve`（`docx` / `perceptual`）

- `~/.dsh/see-now.json` 新增 `tierCurve`，默认 `docx`（原来那套）；写 `perceptual` 换成上游
  0.2.x 的第二套七道阈值 —— 端点收在 3.333 / 0.333 帧每秒（一格最多 3.0 秒、最少 0.3 秒，
  旧表是 3.9 / 0.33 秒），中间六道按等比排、都比旧表低。
- **只影响一张图里格子多大**：切点门槛、多久看一眼、留几帧都不变。`status` 的「模式」行只在
  非默认时多出 `· 阈值 perceptual`（默认 `docx` 一个字符都不占）。
- **只走配置文件，不进工具参数**（照上游：它的 schema 里只有逐次调用的 `tier`）。建管线时读
  一次，**改完要重开 DSH**；写错值留一条 warn 并退回 `docx`。上游第三个值 `custom`
  （自填七道阈值）这一版没搬。
- 离线 A/B：`node scripts/sim.mjs <视频> --tierCurve=perceptual`；`createPipeline` 另有显式
  `thresholds` 入口，留给以后标定。

### 注意

- **它不是「省图档」**：中密度更早进小格子（每张塞更多帧、单帧更小），但低密度那头的阈值反而
  更高（0.333 对 0.26），安静画面会给更大的格子。上游实测 PV 11 张→9 张（-18% token/分）、
  游戏 7→6（-14%）、平均档位 +0.5 —— 收益按内容类型走，不是无条件省 token。

### 验收

- `node --test` 485 全过（新增 `test/tier-curve.test.mjs` 六条：表形状 / `thresholdsFor` 退回 /
  同密度不同档位 / 配置退回 / 端到端接线 / status 段）。
- 真机（`install-dev` 后重启到本版）：`status` 的「模式」行从
  `… · 亮度归一开（暗场/黑边已补偿）` 变成 `… · 亮度归一开（暗场/黑边已补偿） · 阈值 perceptual`，
  其余各行一字未变；删掉 `tierCurve` 再重启即恢复原样。

## [0.1.1-more.39] - 2026-11-27

### Added — 悬浮窗能重启 DSH：改完插件不用再手关手开

- 【本插件设置】底部新增「重启 DSH」：先等当前回合跑完，再关掉旧进程、按原坐标拉起新的；
  新宿主起来后写一条居中提示「已回到 vX（窗发起，宿主 A → B，用时 N 秒）· 工具已注册」。
  执行端是**悬浮窗自己** —— 它是 `detached` 起的，宿主重启它还在；模型所在进程重启不了自己。
- **不设等到空闲的上限**：点下去就记 `waiting-idle` 返回，回合结束自动执行（上限封顶会让
  长回合变成「点了没成」）。要立刻掐断当前回合就 `host_restart.py --restart --force`。
- **模型自己也能排**：`see_now({action:"restart"})` 写一条 `queued` 请求就返回（不阻塞，
  等就是自锁），窗里的小线程每 2 秒看一眼，回合结束后执行；窗没开时直接拒绝。
- **回执自己走进会话**：重启后新宿主除了在窗里落一条居中提示，还会用宿主自己的 followup
  路径投一条「系统回执」进**排队时那个会话**（`run.agent.id`，退回来才用绑定）。这样模型
  不用下一次主动 `status` 去要 —— 不投这一条的版本里，回执只到窗和文件，闭环断在"我去取"。
- 插件启动时写 `~/.dsh/see-now/host.json`：`exe` / `appPid`（Electron 主进程）/ `hostPid` /
  `cwd` / 版本 / 要剥掉的环境变量名。**env 只留 `DSH_HOME`、`DSH_PROFILE`、
  `DSH_PRIMARY_RUNTIME` 三个白名单键，不写密钥。**
- `restart.json` 记重启意图（requested → waiting-idle → killing → launched），新宿主启动时
  收敛成 `done` 并写回执；失败也留相位与原因，窗口照实报。
- **从没有 `host.json` 的旧版升级上来，第一次重启只会报 `degraded`**（进程起来了，但旧插件
  写不出自核记录），不误报失败。从第二次起才有「宿主 A → B · 工具已注册」的完整回执。

### Fixed — 两处确认弹窗的正文压住「我已知晓」

- 「删除这组会话记录」与「隐藏这条气泡」的确认卡：高度原来写死 250、复选框钉在 `h - 96`。
  150% 缩放下正文折出四行，最后一行正好压在勾选项上，字叠成一坨（2026-11-27 截图实报）。
  现在高度按正文**实际折行**算，并补一行余量 —— Tk 的折行优先断在词边界（`DSH`、`trash/`
  这种整段不拆），逐字量会比实际少一行：实测 `body_h=81(3 行)` 而 Tk 画了 4 行。
- 验收：新增调试入口 `DSH_SEE_DELETE_OPEN=1`（自动弹那张卡），150% 缩放下截图确认
  `h=278`、勾选项在正文下方、按钮不被挤掉。

### 注意

- **拉起的命令必须剥掉 `ELECTRON_RUN_AS_NODE`**：桌面 Host 是带它起的，窗口原样继承的话，
  拉起来的 `DeepSeek Harness.exe` 会当 node 跑，面板不亮。
- **关进程按 pid 来，不用 `/T`**：窗口自己在那棵进程树里，`/T` 会把它一起收掉，
  于是"关掉旧的、拉起新的"只做一半。先杀 Electron 主进程，Host 收 IPC 断开自己优雅退出，
  不退再单独补一刀。
- 面板会亮一下：桌面端没有静默启动（判定见 `docs/决策记录.md` 的同名小节）。

### 验收

- `node --test`：新增 `test/host-info.test.mjs`，守住四件容易悄悄写错的事：env 白名单里
  混进密钥、poison 名单漏掉 `ELECTRON_RUN_AS_NODE`、原子写留下 `.tmp`、同进程内部重载
  被当成一次重启完成。
- `python scripts/check-restart.py`：用假应用 + 假 Host + detached 假窗口跑完整条链路，
  覆盖正常一轮、坏坐标拒绝且不误杀、起不来要停手、等空闲超时不动进程、排队到回合结束
  才动手、旧版插件只报 degraded。
- 真机（2026-11-27）：第一次 11:35 点，窗口等到回合结束才动手；新 Electron 的父进程正是
  窗口自己。第二次 11:41 点（`.39` 已装），新宿主写出 `host.json` 并落回执
  「已回到 v0.1.1-more.39 · 工具已注册」，`restart.json` 收敛 `done`（14 秒）。
  旧宿主在回执里记成 `?` —— 升级前没有 `host.json`，那是第一次的固有形状。

## [0.1.1-more.38] - 2026-11-27

### Added — 读字幕：屏幕底部那条字幕变成文本

- 看视频 / 直播时按 1–2 帧/秒把底部条带送本机 OCR（Windows 自带识别器，不联网、不下载模型），
  认出的字随唤醒消息和图片一起交付。设置页新增一组**预设 n 选 1**：「无（默认）」/「游戏模式」/
  「读字幕模式」（`text.fps: 2`）/「关读字幕」——互斥，一次点击改写 `gameMode` / `text.enabled` /
  `text.fps` 三个键，改完 1.5 秒轮询即时生效（不用重启）。
- **静默暂停**：条带连续 10 秒没变化就暂停 OCR，有变化立刻恢复。看视频时不会触发（实测最长连续
  静默 3.5 秒）；挂机打游戏 / 看静态界面时开销接近零——场景由画面自己判断，不用用户声明。
- 「检查当前选项是否生效」多一行「读字幕：配置 X fps ／ 运行 Y fps」；切预设的气泡改成
  「预设：<名字>（细节）」，四档都覆盖。

### Changed — 条带默认从 0.84 起改成 0.80

- `text.band` 默认 `[0.80, 1.0, 0.10]`。原来从 0.84 起，真实字幕画面的字顶落在 0.80–0.82，
  0.84 会切掉字顶：严格命中从 1/20 回到 12/20，端到端入流 71→93、覆盖率 48%→60%。
  手动写过 `text.band` 的不会被覆盖；`preset:"subtitle"` 出的图仍是 0.84（两条路从此不同口径）。
- `text.fps` 与闸门 `confirmGapMs` 联动：后者默认按 `900 / fps` 自动算——2 fps 忘了改会让
  确认数从 152 掉到 102，不能让用户同时记得调两个数。

### 实测（2026-11-27，B 站 p2 1080p 真实画面，310 秒）

- **分辨率下限**：画面宽 ≥ 480px（条带 384px）才读得出；320px 不可用，`scale` 放大救不回。
- **1 fps → 2 fps**：确认 78 → 152、未确认 112 → 76；3 fps 没有额外收益。
- **静默暂停**：静态画面 60 秒只送 OCR 10 帧（原先 60）；字幕视频 310 秒送 310 帧、行为不变。

## [0.1.1-more.37] - 2026-11-27

### Added — 「折叠气泡」开关：折叠时收到新消息弹不弹预览

- 折叠态收到模型的新消息会弹一条预览气泡（头像 +「新消息」+ 全文）。现在这条可以关：
  【本插件设置】新增「折叠气泡」一行（开 / 关，默认开），写 `~/.dsh/see-now.json` 的
  `collapsedBubble`。**即时生效**：窗口每条消息现读配置，点完下一条消息就按新值走，
  不用重启 DSH。
- 关掉只影响气泡：消息照常进历史 / 收藏 / 回顾窗，朗读范围也不受影响；关掉时如果正有
  一条气泡在飘，会当场收回、窗高缩回折叠条。
- 只认真正的布尔：写成字符串 `"false"` 是真值，类型不对回默认（开），不让气泡静默消失。
- 设置页的「即时生效」提示行拆成三行：屏幕读取 / 关窗后 / 折叠气泡三项即时生效，
  其余重启生效。
- 单测：`scripts/check-notif-toggle.py`（无 GUI）+ `test/notif-toggle.test.mjs`。

## [0.1.1-more.36] - 2026-11-27

### Fixed — 【关联变更】预填「有时候」不是主窗当前会话

- 根因是窗口进程直接扫 Electron Local Storage 的**磁盘副本**：`setItem` 同步写内存、
  Chromium 异步落盘（刚切完会话马上开输入行会读到上一个）；leveldb 压缩成 `.ldb` 时键做
  前缀压缩，`dsh.sessions.current` 可能只剩 `s.current`（本机实测），按完整键名扫描返回空。
- `client.js` 现在在渲染层读 `localStorage['dsh.sessions.current']`（内存态），每 2 秒变了才
  POST 到新增的 `POST /dsh-see-now-window/current`；`src/focused-session.js` 把它落成
  `~/.dsh/see-now/current-session.json`。`session_hint.py` **优先读这份文件**，读不到才退回
  leveldb 兜底。
- 兜底同时修一个旧 bug：最新一条键记录是权威 —— 主窗清空选择（值 `{}`）时返回空串，
  不再往前翻旧记录、把一个已取消的会话填回来。

### Added — 从 GUI 打开悬浮窗 = 关联到当前会话

- 左上角按钮的 `POST /dsh-see-now-window/open` 现在带 `sessionId`；Host 先写
  `see-now.json` 的 `session`（核对过 sessions 目录存在才绑）再开窗。已经开着的窗不重启，
  靠既有 2 秒轮询自己换绑，窗里落两条关联提示；按钮旁的状态文案会说明「已关联 / 已换绑」。
- 单测：新增 `test/focused-session.test.mjs`；`open-window` / `session-hint` 两组补了路由、
  优先级与清空语义。

## [0.1.1-more.35] - 2026-11-27

### Changed — 浮窗发图的源文件门槛 4MB → 32MB；回顾窗也能引用选中文字

- `src/index.js` 的 `RELAY_IMAGE_BYTES`：4MB → 32MB。原来的 4MB 是内联 base64 时代的保守值；
  现在走 `attachments.saveImage()`，DSH 的附件库自己会把图归一化到 2048² 像素 / ≤4MB
  （源图准入 50MB），插件不该抢在它前面把手机照片挡回一行路径。
- `examples/floating-chat/window.py`：回顾窗（回顾 / 收藏页）的气泡右键多了「引用选中文字」；
  点完会**关掉回顾窗、把主窗带到前面**、焦点进输入框 —— 回顾窗是独立 Toplevel 且同样
  topmost，不这样做 chip 会被它盖住。代价是回顾页的滚动位置会丢。
- 单测：`test/relay-image.test.mjs` 新增「>4MB 也交给 saveImage」；`scripts/check-quote.py`
  新增「回顾窗引用 → 关窗 + 主窗前置 + 焦点」。

## [0.1.1-more.34] - 2026-11-26

### Fixed — steer 时的插话说明迟到；纯图消息在主窗无文字可搜

- `src/index.js`：relay 的说明那条（「先说话，再干活」）改成**只在 `steer`（消息插进
  正在跑的一轮）时投**，`followup`（从空闲起一轮）不投 —— 说明原来跟着消息一起发，
  第二条会被宿主排到空闲才 splice，用户几分钟后突然收到一张旧卡片（23:04、23:29、23:39
  各一次）。`.31` 起正文会镜像进浮窗，从空闲起的那一轮不需要这条说明。
- `src/interject.js` 的 `relaySendText()`：纯图（拆完 markdown 没正文）改回补一行 `[图片]` ——
  `.33` 留空导致这条消息在主窗里没有文字，搜索 / 引用都抓不到。
- `src/timer.js` 的 `followupMessage()`：内容块顺序改成**图片在前、文字在后**（和浮窗原文
  的「图片 markdown 然后正文」一致），纯图补的 `[图片]` 就落在图片下面当图注。
- 单测：`relaySendText` 4 条按新口径；新增「图片排在文字前面」1 条。

## [0.1.1-more.33] - 2026-11-26

### Fixed — 浮窗纯图消息在主窗多出一行 `[图片]`；插话提示里「普通回复看不到」已过时

- `src/interject.js` 新增 `relaySendText()`：浮窗发**纯图**（拆完 markdown 没有正文）时，
  用户那条消息的正文留空 —— 主窗里只显示图，不再多一行 `[图片]` 排在图片上面。
  说明那条（`relayInstruction`）仍用 `[图片]` 占位，否则会写成「引用了一段内容，见上一条」。
- `INSTRUCTION`（插话提示）改写：正文从 `.31` 起也会镜像进浮窗，原句「普通回复悬浮窗里
  一个字都看不到」已经不成立；`say` 从「下一次调用必须带」放宽成「想让用户听见就带」。
- `say` 的 README 口径同步：它是唯一**会被念**的通道，普通回复也会进窗；tool description
  没动（模型侧体积预算 7500 字符只剩 24 字余量，这句的「此刻」仍成立，改动放 instruction 里）。
- 单测：`relaySendText` 4 条；插话提示的逐字用例按新文案更新。

## [0.1.1-more.32] - 2026-11-26

### Added — 主窗发来的图片也进浮窗

- `src/mirror.js` 的 `mirrorTextOf()` 认得用户消息里的 `image` 块：按
  `attachment.attachmentId = "sha256:<hex>"` 找到附件对象
  `~/.dsh/attachments/v1/objects/<hex 前两位>/<hex>`，把 `![图片](<绝对路径>)` 写进
  `chat.jsonl` —— 浮窗本来就按绝对路径加载本地图（不看扩展名），所以**直接引用、不复制**。
  以前带文字的图文消息只同步了文字，浮窗里看不出这条发过图。
- 图文混排按原块顺序拼；纯图片就是一张图；对象被清理 / 不是 sha256 存储 → 退回一行
  `[图片]`（`.31` 的行为）。
- 新增 `imageMarkdownOf()` 与单测；`node --test` 全绿。

## [0.1.1-more.31] - 2026-11-26

### Added — 浮窗补齐会话里的模型正文（关窗也同步 + 回填）

- `src/mirror.js` 新增 `onAssistant()`：绑定会话的 `assistant/message` 正文（只取
  `type:"text"` 的块，3000 字截断）也写进 `~/.dsh/see-now/chat.jsonl`，条目带
  `origin:"dsh"` / `mid:"<sid>:<seq>"` / 会话事件时间。**窗关着也写** —— 以前
  `mirrorAssistantText` 在窗没开时直接返回，于是关窗一段再打开，回看只有用户半边。
  朗读仍只在窗开着时（关窗时排进语音队列，只会在下次开窗补念一堆旧话）。
- 回填加一条**独立游标** `assistantThroughSeq`（`session-mirror.json`）：用户游标被
  后面一条 user 推走时，「正文在它之前、当时窗没开」的那批仍补得到。30 天 / 最近
  500 条，跳 fork 继承前缀。
- 旧条目没有 `mid`：回填前按「同文 ≤10 秒」与「已被 `say` 覆盖、占比 ≥30%、≤120 秒」
  对 `chat.jsonl` 里已有的 assistant 条目去重，`say` 写过的句子不会再来第二条。
- `src/chat.js` 的 `pendingStartupEntries()`：`origin:"dsh"` 的 assistant / meta 跟镜像
  user 一样「跳过但不停」—— 会话镜像不是「浮窗这句话有人回了」的证据，否则回填的正文
  会把一条真没投出去的浮窗消息挡在 break 后面。
- 开关语义：`"mirror": {"users": false}` 现在停的是「会话内容同步」（用户消息 + 模型
  正文的实时 / 回填），窗里 `say` 的气泡不受影响；`"backfill": false` 只停回填。

## [0.1.1-more.30] - 2026-11-26

### Fixed — 浮窗发图把会话打成「DeepSeek Messages transport failed」

- `src/index.js` 的 `loadRelayImages()` 原来把浮窗正文里的本地图片读成 base64，拼成
  `{type:'image', data, mimeType}` 投进会话。**这不是 DSH 认的形状**（合法形状只有
  `{type:'image', attachment:{attachmentId,…}}`），而 `agent.followup()` 这条路上没有准入
  校验，坏块原样进了持久历史：DeepSeek adapter 准备请求时读 `block.attachment.width` 抛
  TypeError，被最外层兜底包成 `TRANSPORT` —— 界面上是「DeepSeek Messages transport
  failed」，重试 5 次全废，**并且之后每一轮连纯文本都失败**，会话被永久锁死
  （2026-11-26 实炸 `session-cb8c0785`）。
- `loadRelayImages()` 改成 async：逐张 `attachments.saveImage()` 换成附件引用再投；没有
  附件服务 / 读不了 / 超 4MB / 格式不认 / 超 4 张一律退回原 markdown（路径留在正文里，
  模型仍可沿路径自己读）。
- `src/timer.js` 的 `followupMessage()` 只接 `{attachment}`；遇到内联 `{data}` 直接抛错，
  让这一条投递失败（会出现在 `relay.log` 和窗口的「发送失败」上），不再静默把坏块塞进会话。
- `test/relay-image.test.mjs`（新）：5 条守门测试，其中一条专测「内联 base64 形状必须投不进去」。

## [0.1.1-more.29] - 2026-11-26

### Added — 浮窗同步主窗用户消息（功能 1）

- `src/mirror.js`（新）：绑定会话里用户亲手打的 `user/message` 实时写进 `~/.dsh/see-now/chat.jsonl`
  （条目带 `origin:"dsh"` + `mid:"<sid>:<seq>"` + 会话事件时间），并在插件启动 3 秒后 /
  换绑时回填最近 500 条 / 30 天。水位 `session-mirror.json` 只在写盘成功后推进；启动扫
  `chat.jsonl` 尾部 4000 行的 `mid`，补「写成功但水位没落盘」的崩溃窗口；跳过 fork 继承前缀。
- `src/chat.js`：`appendChat` 支持 `{sid, at, mid, origin}`；新增 `isFloatUserEntry()`
  （`role==="user" && origin!=="dsh"`）与 `pendingStartupEntries()`。
- 四个消费点改用 `isFloatUserEntry()`：启动补投、relay 增量、常驻循环、阻塞 watch ——
  镜像条目不会被重投，也不会让 watch 误判「用户插话」。
- 窗口侧：`ChatFeed` 去重键加 `mid`、按 `at` 稳定排序、截断保留最近 200 条；
  `_history_entries` 先按 `at` 排再取 500（回填的旧条目在文件尾，按写入顺序截会挑中最旧的）。
- 开关：`~/.dsh/see-now.json` 的 `"mirror": {"users": true, "backfill": true}`，缺省都开；
  `users:false` 一键停实时 + 回填。

### Added — 气泡选区「引用选中文字」（功能 2）

- 主聊天窗气泡有选区时，右键菜单多「引用选中文字」：输入区出现引号 chip（开 / 闭引号 +
  单行预览 + ×），可点 × 或光标在正文开头按退格 / Delete 删除；没有正文也能只发引用。
- 发送按 DSH `formatQuoteText` 编码（每行 `> `）+ 空行 + 正文；DSH 主窗渲染成引用，
  relay 的 200 字截断不作用于引用块，模型看到完整引用。单次引用上限 4000 字。
- 浮窗自己的气泡认同一套 `>` 行（只对 user 气泡）：左侧 2px 竖条 + `#a9c4e0` 文字；
  摘要态的 2 行预算把引用行也算进去；选中复制得到去掉 `>` 的原文，「复制全文」仍是原始 Markdown。
- `examples/floating-chat/quote_text.py`（新，纯函数）+ `scripts/check-quote.py` 无 GUI harness。
- 已知边界：v1 只有一条引用、只在主聊天窗（回顾窗不提供）；引用里的 `>` 会变成 `> > …`。

### Changed — 浮窗消息在主窗显示成用户气泡

- relay 原来把用户消息和「先说话再干活」说明包成一条 `source.kind:"see-now"` 消息，DSH
  客户端把它渲染成「收到执行请求」触发卡：主窗里看不到用户自己的气泡，引用也不按 Markdown
  渲染。现在拆两条：消息走 `source.kind:"user"`（主窗用户气泡、引用块正常），说明单独走
  `see-now`（仍是触发卡）。
- 新增 `~/.dsh/see-now/relay-user-ids.json`：relay 代投的消息 id 落盘（最近 200 条），
  mirror 的 live / 回填都跳过这些事件，避免浮窗刚发的话被镜像回灌成第二条。
- 浮窗里的本地图片（`![图片](路径)`）转成主窗的图片内容块（单张 ≤4MB、最多 4 张；
  超限 / 读不到保留原 markdown）；网络图不搬。

### Fixed

- `src/interject.js`：`interjectNote()` 在 `at=null` 时印出 `@08:00:00`（`Number(null)=0`）；
  带引用的插话现在把引用块原样放最前、说明只放引用之后的正文。

### 验证

- `node --test`：387 项 / 384 过 / 0 失败 / 3 skip（新增 `session-mirror` 14 条、
  `quote-text` 2 条、`interject-quote` 5 条）。
- `python -m py_compile` 三文件 OK；`python scripts/check-quote.py`、
  `python scripts/check-feed-order.py` 均 exit 0。
- 待补：装 profile 后重启 DSH 的 A/B/C 实机验收。

## [0.1.1-more.28] - 2026-11-26

### Fixed — 麦克风：回移上游 v0.2.9 的三处修复（issue #66）

- `examples/floating-chat/mic.py`：模型目录不再写死 `D:/asr-local/models-sherpa`；按
  `--models-dir` → `DSH_ASR_MODELS` → `<DSH_HOME>/asr-models/sherpa` → 旧开发机路径找。
  **显式目录缺文件直接退出 2**，报出缺哪几个，不再静默回退；`--engine http` 只校验
  `silero_vad.onnx`。`main()` 改成 `return run(args)`，退出码不再被吞。
- `examples/floating-chat/window.py`：`_poll_chat` 不再每 250ms 清麦克风状态，改由
  `_on_mic_exit` 接管；子进程 stderr 用 `PIPE` 泵进内存（最后 20 行、跳过 `识别` 开头的
  转写行、不落盘）。异常退出时状态行显示 `麦没起来：…`（模型缺文件 / 缺依赖 / 设备打不开），
  用户主动停才清空。
- 本仓额外适配：`_mic_models_from_asr()` 从 `~/.dsh/asr.json` 的 `--vad` / `--punct`
  反推 mic 的 sherpa 目录，设给子进程的 `DSH_ASR_MODELS`。该文件的 `--models` 是 ASR
  服务的 SenseVoice 目录，直接指给 mic 会被新校验判成「模型不完整」。
- 文档：README / INSTALL 的模型目录与排查路径同步；不再生成 `mic.log`（转写内容不落盘）。

### 验证

- `node --test`：366 项 / 363 过 / 0 失败 / 3 skip。
- `python -m py_compile` 两文件 OK；ASR venv 跑 `mic.py --from-file 0.wav --dry-run`
  出字、exit 0；空 `--models-dir` exit 2；无 Tk 探针把状态跑到
  `麦没起来：挂了：Error querying device -1`（本机无输入端点）。
- **未验证**：真实麦克风成功路径（本机没有可用输入端点）；GUI 状态行的实际渲染。

## [0.1.1-more.27] - 2026-11-26

### Added — 「屏幕读取」总开关：用户侧唯一按得下的闸（档 B）

- `~/.dsh/see-now.json` 加 `enabled`（默认 `true`）。关掉后 `watch` / `start` / `peek` / `region`
  一律硬拒（`reason:"disabled-by-user"`），**连显式 `source` 也不放行** —— 它表达的是
  「我不许你看屏幕」，不是「这一轮不想看」。闸在 `runner.guardReason()` 的第一判，
  比 `hung-up` / `file-ended` 都早。
- 入口只有一个：悬浮窗 →「本插件设置」→「屏幕读取」→「关」。**模型没有任何 action
  能打开它**。关掉时停采集、**窗不关**（入口就在窗里，关了等于把人锁在门外）；
  设置卡写盘后 1.5 秒内生效，不用重启。
- `status` 第一行报「总开关：开 / 关」，第二行报「关窗后」那一档；工具描述补了一段：
  `disabled-by-user` 不是故障、重试没用、换参数也绕不过去、只有用户能开。
- `enabled` 写成字符串（`"false"`）会报一条 warning 并回默认 —— 字符串是真值，
  静默当开等于用户以为自己关了、其实一直开着。

### Added — 「关窗后」四档：`onWindowClose`

- `stop`（默认，= 现在这套行为：停画面 + 停听觉 + 挂断）/ `ears` 留耳 / `rise` 可抬头 /
  `ghost` 隐身。**未配置时与 `0.1.1-more.26` 完全一致**。
- 循环按档位分流（`loop.js` 的窗判定）：`ears` / `rise` 停画面、循环继续听；
  `rise` 在下一次叫醒时自己把窗开回来；`ghost` 画面和听觉都不停，
  也不再把「窗没了 = 挂断」当判据。
- `ears` / `ghost` 下 `watch` / `peek` **不再自己支窗**（`runner.setAutoOpenWindow()`）——
  「关掉又被弹回来」正是社区抱怨的那条。
- 设置卡新增「屏幕读取」（布尔）与「关窗后」（四档）两行，四档每行下面一行小字写实际功能
  （「收工 / 隐身」这种短名单看不出区别）；这两项点完就生效，其余仍是重启生效。
- 窗没开着时 `say` 会在工具结果末尾明确说「没有气泡可投、只有会话记录」，
  不再让模型以为用户看见了。

### 验证

- `node --test`：366 项 / 363 过 / 3 skip（新增 `test/screen-gate.test.mjs` 7 条）。
- 实机 1→9 按验收表逐条走，发版前做完。

## [0.1.1-more.26] - 2026-11-25

### Fixed — 连点两下会开出两个窗（抄上游 #75 的「单飞」闸）

- `src/window.js`：`openWindow()` 拆成「闸 + `openWindowOnce()`」。pid 要 spawn 之后 700ms 才写
  （那时才敢确认它没自己退出），这 700ms 里谁来问都是"没窗"；而直接调开窗的有三条路 ——
  左上角入口的路由（`open-window.js`）、`watch` 的 `window show`（`index.js:1963`）、
  常驻循环的 `ensureWindow()`（它自己那把锁管不到前两条）。两处挤进这 700ms 就各 spawn 一个：
  用户看到两个窗，pid 文件只记得后一个，前一个成了再也收不掉的孤儿。
  现在在飞期间后到的调用**共享同一个 promise**（`force` 也不例外），结束后放开。
- 实测（临时 `DSH_HOME` + 一个只 sleep 的假窗口脚本）：并发两次，修前起 **2 个进程**、
  修后 **1 个**；`test/window-single-flight.test.mjs` 两条，把闸撤掉会红
  （报「并发开窗起了 2 个进程（单飞没生效）」）。

### Fixed — `chat.jsonl` 撞权限错误时，窗里这句话写不进去

- `examples/floating-chat/window.py`：`append_user` / `append_notice` 的写入口抽成
  `_append_chat_line()`。`PermissionError` 时不再直接失败，而是**整份读出 + 临时文件 +
  `os.replace()`** 换掉 —— 新文件的 ACL 由目录继承，坏 ACL 随旧 inode 一起没了；
  重写也失败才抛**原始**错误。失败时输入框照旧不清空，状态行补一句
  「文件被占用或权限不足；关掉多余的窗再试」（上游 #75 同款）。
- 验证：用假 `open` 精确打两条分支 —— append 被拒时重写成功（两行，最后一行是新的），
  连临时文件也拒时抛的是指向 `chat.jsonl` 的原始 `PermissionError`，不是 tmp 的路径。

## [0.1.1-more.25] - 2026-11-20

### Docs — DSH 升级后要重装的依赖清单

- README 在「适用范围」下补一节「DSH 升级后要重装的依赖」：必须 `tkinter` / `Pillow` / `mss` / `numpy`；
  可选 `windows-capture`、`winrt-runtime` + `winrt-Windows.Media.Ocr`、`pyaudiowpatch`、`edge-tts`、
  `dxcam`、`sounddevice`。写明「装进托管 runtime 的包会被升级带走」，以及用独立 Python +
  `~/.dsh/see-window.json` 的 `python` / `listenPython` 避开的方式。
- `INSTALL.md` 同步：升级后先 `--check`，缺了按表补；`ffmpeg` 是 DSH 自带二进制，不在这个名单里。

## [0.1.1-more.24] - 2026-11-20

### Added — `action:"crop"`：原生 1:1 截一块

- `see_now({action:"crop", region:"x,y,w,h"})` 直接返回主屏物理像素的 1:1 PNG 块：不缩放、不拼图、不落盘。
  给「读小字 / 认桌面图标 / 定位后再画圈」用——块内 `(u,v)` 的屏幕坐标 = `region` 左上角 + `(u,v)`。
- 实现走已有的 ffmpeg gdigrab 区域路径（`-offset_x / -offset_y / -video_size`），不新增 Python 依赖；
  一块按面积 220 万像素封顶（约 1.3k token），不改 `region.json`。
- 文档：README / `docs/机制.md` 补「原生截块」，并写明定位顺序：`watch` 整屏找区域 → `crop`
  只裁那块读细节 → 算坐标 → `pointer` 画圈。

## [0.1.1-more.23] - 2026-11-20

### Added — `action:"pointer"`：指一个坐标并等信号（默认关）

- 在屏幕坐标画一个圈/箭头 + 标签，然后停住等：`click`（左键按下，回报 `inside:true/false`）、
  `change`（那个坐标上换了窗口，`WindowFromPoint` 句柄变化）、`none`（画完就返回）。
  到点 `timeout`；Esc / 右键 `cancelled`（`ok:false, reason:"cancelled"`，与 `region` 的取消约定一致）。
- **默认关**：`~/.dsh/see-now.json` 的 `pointer.enabled`，开发期 `DSH_SEE_POINTER=1`；
  不进设置页（设置页在共用的 `window.py` 里）。
- 实现：`examples/floating-chat/pointer.py`（一次性进程、DPI aware、鼠标穿透、`GetAsyncKeyState` 轮询）
  + `src/pointer.js`（校验 / 额度 / 超时）+ `src/index.js` 分支 + 7 个 schema 参数
  + `scripts/pointer-smoke.mjs` 人工验收脚本。不碰 `window.py`、不用全局热键。
- 已知边界：只支持主屏；D3D 独占全屏下覆盖层不显示（先切窗口化）；`change` 看不到翻页 / 滚动；
  同一会话每分钟 ≤6 次。

## [0.1.1-more.22] - 2026-11-20

### Fixed — 【关联变更】的预填对齐 DSH 主窗当前会话

- 预填改为读 **DSH 主窗当前打开的会话**（Electron Local Storage 的 `dsh.sessions.current`，
  见 `examples/floating-chat/session_hint.py`），不再猜「绑定之后新建的会话」。2026-11-20
  实报：主窗开的是 `b5a28c79`，输入框却预填了一个从没用过的空会话 `4c36066b`。
- 兜底（DSH 没开 / 读不到）仍按「最新未绑定会话」，但**空会话不算**：一条 user 消息都没有的
  会话以前永远最新，现在跳过。顺带修了多帧日志只解第一帧的问题（要 `read_across_frames=True`
  才看得到消息）。
- 新增 `test/session-hint.test.mjs`（5 条）。

## [0.1.1-more.21] - 2026-11-20（未单独发版，随 .22 发布）

### Fixed — SAPI / DeepSeek 的语音标记不再失配

- **SAPI**：`〔…〕` / `【…】` 单独出现也会触发 SSML（以前触发条件只有 `**` / `‖` / `~`，
  重读静默失效）；情绪前缀 `【急】/【柔】` 换成语速并从正文剥掉，不会再被当成正文念出来。
  加粗不再参与朗读（进 SSML 前剥掉），去掉已不用的 `splitEmphasis` 导入。
- **DeepSeek**：送合成前剥掉 `〔…〕` / `【…】` / `‖` / `~`（接口不收标记）；`**加粗**`
  不再折成「，…，」停顿，只剥掉。
- 新增 `test/voice-markers.test.mjs`：把两个适配器的「文本 → 要念的东西」钉住。

### Docs

- README 与 `see_now` 的 schema 跟上 .19/.20：加粗只排版、重读是 `〔…〕` / `【…】`、
  `【急】` 实际是语速 `+15%`（音量只在有重读段时生效）、`notify` / `reaction` 的新文案、
  `options.emphasis` 的键位与默认值，以及三个适配器各支持到哪一层。
- edge 适配器的过期注释同步（「加粗怎么念」「edge-tts 不支持 SSML」都已不成立）。

## [0.1.1-more.20] - 2026-11-20

### Added — 重读走 edge 原生 SSML（`〔…〕`）

- **`〔…〕` 标重读段**：`要一直〔顺〕时针搅拌药水` 只重读「顺」。实现是劫持 `edge_tts` 的 SSML
  （`examples/edge-ssml-synth.py`），一次合成、同一个嗓声，没有接缝。
- 重读段的 `pitch` 由**合成时**渲染（`+15Hz`），不是事后移调——所以不会换嗓声
  （事后移调的谱包络差 0.044，实测听感就是换人）。
- **服务端限制**：最多 2 段 `<prosody>`，第 3 段起 `NoAudioReceived`；所以重读只能是一段连续文本。
- 加粗仍只管排版；`‖` 换气口、`~` 拖音、`【急】/【柔】` 情绪前缀不变。


- **`【…】` 与 `〔…〕` 等价**：模型更顺手写方括号，两种都认（情绪前缀 `【急】/【柔】` 仍在开头）。
- **通知文案带重读**：`notify` 念「我发了【新】消息」，长消息提示念「我发了很【长】的一条消息，你暂停看看吧」；
  气泡里**不显示**这些语音标记（`saidShown` 剥掉 `〔〕【】‖~`，朗读仍用原文）。

### Fixed

- **主动停采不再写成 `lastError`**：以前 `stop()` / 关窗 / 重启都会留一条假的「ffmpeg 退出（N 帧 / Ms）」，
  看着像故障。现在 `spawnFrames` 的 resolve 带 `stopped: true`，runner 只把"真的自己没了"记成错误。
- **SAPI 适配器标记与 edge 对齐**：`〔…〕` 表示重读段、`**加粗**` 只管排版；`‖` → `<break>`、`~` → `x-slow`。

## [0.1.1-more.19] - 2026-11-20

### Changed — 语音不再跟着加粗走（2026-11-20）

- **加粗只管排版，不进语音**：排版的重音和口语的重音标准不一样，按 `**` 切词会让接缝
  落在词中间（「我要一直｜顺时针｜搅拌」），重音还会落错字（「顺时针」的重音在「顺」）。
  现在一条 `say` **整句一次合成**，没有接缝，也没有「几个人接力读」。
- 语音只剩两个标记：`‖` 换气口（换逗号合成、内部静音压到 200ms）、`~` 拖音（整句放慢）；
  外加 `【急】` / `【柔】` 情绪前缀。
- 随之作废：`absorbMax` / `absorbTailMax` / `maxStrongChars` / `shortUtteranceMax` / `gapMs` /
  `rate` / `pitch` / `pauseMs` 这些按词切段的参数（代码里还在，但已不参与朗读）。

### Changed — 语音表达（edge-tts 的重读）

- **重读以速度对比为主**：非重点 `+10%`、加粗处 `+0%` + 音量 `+15%`，音高不动。依据：实测移调会改
  音色（谱包络余弦距离 `+2` 个半音 0.044），变速不会（`--rate=-12%` 0.0001、`atempo` 0.0012）；
  音量只抬一点点：抬多了「快慢刀」这类词会发飘。
- **接缝留出固定气口**：每段首尾各裁到 50ms，中间补到 `gapMs`（默认 200ms）。
  太小像抢话、太大像顿号。
- **分段合成不再凭空多停顿**：edge 每段自带 0.65–0.9s 尾静音，拼接前先裁掉
  （一句 10.94s → 7.32s 的那次实测就是它）。
- **表演提示不念**：`（发抖）` 这类 ≤8 字、不含数字/拉丁、且贴着句子边界的括号内容先剔掉再念；
  `（第二阶段）` 这种前后都是字的真内容不动。
- **`~` = 拖音**：去掉波浪号、把含它的那一段放慢（-22%，每多一个再 -8%，封顶 -45%）。
  没加粗没标点时整句会一起慢——慢容易被听成撒娇，这句来自 2026-11-20 的实听。
- **新增 `‖` 换气口**：先把 `‖` 换成逗号、一次合成，再把内部静音压到 200ms。
  切段合成会让后半句带句尾下落 + 新起音，听起来是「重新开口」而不是换气。
- **接缝不落在词中间**：加粗词前缀若 ≤ `absorbMax` 个字（默认 6），并入重点段——
  「眼睛闪**红光**」按「眼睛闪红光」整体念，接缝退到上一个顿号。
- 段首标点会挪到上一段末尾：`‖` 变成逗号后常常正好落在段首，edge 对「逗号开头」的文本
  合成不出音频（synth failed）。
- **重点只标短词**：加粗超过 `maxStrongChars`（默认 4）个汉字就按普通念；焦点落在具体名词上，
  不落在副词 / 祈使词上（「千万别站在**红圈**里」）。
- **不拆词**：`小**心**` 会把词切成两半、像断字，被否；加粗的最小单位是一个词。
- **词内不落缝**：加粗词前面 ≤ `absorbMax` 字、后面 ≤ `absorbTailMax` 字（虚词）并进重点段。
- **段间气口** `gapMs`（默认 200ms）替代原来的 20ms 重叠；太小像抢话、太大像顿号。
- **情绪前缀** `【急】` / `【柔】`：映射到非重点速度、气口与音量；带前缀时短句也切段。
- **短句不切段**：`shortUtteranceMax`（默认 8 字）；**句末重点段尾部硬切** 0ms，不留淡出。
- `pauseMs` 默认 `0`；`baseRate` / `breathMs` / `gapMs` / `absorbMax` / `absorbTailMax` / `maxStrongChars` / `shortUtteranceMax` / `baseVolume` 新增。
  全部可由 `~/.dsh/voice.json` 的 `options.emphasis` 覆盖，热读。

## [0.1.1-more.18] - 2026-11-20

### Added — 朗读范围（`speakScope`）

设置页新增「朗读范围」一档（收起一行、点开才摊；**热读**，改完不用重启）：

| 档 | 什么时候念 | 念什么 |
|---|---|---|
| `off`（默认） | —— | 只有 `say` 会念，普通回复只有字 |
| `notify` | 有新回复 | 一句「有新消息」 |
| `reaction` | **陪看循环在跑时** | 模型的即时反应；超过 200 字改念「我发了一条很长的消息，需要你暂停看看」 |
| `full` | 任何回复 | 整条念完（不截断）；只对免费声音生效 |

`full` 撞上付费音色（DeepSeek 官方）时**自动按 `reaction` 念**；切到 DeepSeek 时窗口也会把 `speakScope=full` 落成 `reaction`。

### Added — 语音表达

- 念之前先抹 Markdown：代码块 →「（这里有一段代码）」，行内 `code` 去反引号，链接只留文字，标题/列表/引用去前缀；
- **加粗会重读**：edge-tts 按段合成（加粗段 `--rate=-12%`）再拼接；SAPI 用 `SpeakSsml` + `<emphasis level="strong">`；DeepSeek 接口不收 SSML，用「，…，」停顿代替。
- status 与【检查当前选项是否生效】都会报「朗读范围」，并标注付费音色下的降级。

### Fixed

- 检查行的「声音」按 spec 精确比对，`key 来源：environment / stored` 只对 DeepSeek 档显示（不再被路径里的 `deepseek-harness` 误判）；
- 展开/收起设置页不再整页闪一下（就地重画）。

## [0.1.1-more.17] - 2026-11-19

### Added — 声音（TTS）

- Windows 两个内置适配器：`examples/voice-edge-tts.mjs`（微软在线语音，默认 `zh-CN-XiaoxiaoNeural`）、
  `examples/voice-sapi-win.mjs`（系统 `System.Speech`，离线）；加上 `examples/voice-deepseek-tts.mjs`
  （DeepSeek 官方 `/v1/tools/tts`，音色 `stella` / `tide`）。
- 设置页「声音」一档：收起时一行（当前值 + ▾），点开才摊出 `关 / edge-tts / DeepSeek（海星）/ SAPI（系统）`，
  选完自动收起。`voice.json` 是热读的，换档不用重启 DSH。
- 【检查当前选项是否生效】多报一行「声音」：`已接上 ✓` / `✗（原因）`，DeepSeek 档还会带
  `（key 来源：environment / stored）`。

### Fixed — 声音链路

- **请求前先同步凭据**：插件启动时与每次工具调用前读一次 DSH 凭据库，让设置里填的 key 立刻可见。
- **凭据优先级**：`环境变量里的 sk-` > `凭据库里的 sk-` > `凭据库里的 ID`（ID 一律忽略）。
  之前是无条件用库里的值覆盖 `process.env`，用户 `setx` 会被一个 36 位 Tracking ID 盖掉。
- **错误按 spec 归属**：切过档之后，`edge-tts` 不会再背上 `DeepSeek` 的 401。
- **检查动作自己重挂声音**：检查由定时器触发，以前会看到"旧适配器还挂着"，现在先切到位再比对。

### Fixed — 设置页

- 展开/收起改成**就地重画**（复用同一个 Toplevel），不再整页闪一下。
- 胶囊按钮展开态衬底统一为 `#17324f`。

### Notes

- **不要填 Tracking ID。** 开放平台 key 列表里 `Tracking ID` 与 `Key` 两列相邻、Key 打码，很容易复制错；
  Tracking ID 拿去请求会稳定 `401`。认准 `sk-` 前缀。
- DSH 托管的那把 key 只把 ID 交给插件、secret 不落盘，所以插件仍需要自己的一份：
  `setx DEEPSEEK_API_KEY`（改完重启 DSH）或 `voice.json` 的 `options.apiKey`（热读）。
- `node --test`：325 通过 / 0 失败 / 3 跳过。

## [0.1.1-more.16] - 2026-11-19

### Added — 悬浮窗设置页

- 「关联变更」展开行右侧新增【本插件设置】胶囊（再点一次收起）；卡片可按住标题栏拖动；右上角 ✕ 放大到 18 号。
- 当前感官模式四选一：视听都开 / 仅看 / 仅听（使用黑听抬头机制）/ 无。点一行**即时生效**：前两档起采集 + 常驻循环，仅听进黑听（listen 循环），无则全停。
- 游戏模式开关：临时把节奏切到 `game-economic`（切点门槛 80、最多 20 秒叫一次），关掉恢复原档；**不写 `defaultPace`**。开关时在窗里落一条居中系统气泡，并给模型留一条 note（不额外起一轮模型调用）。
- 【检查当前选项是否生效】胶囊：宿主逐项比对「配置值 vs 本次 apply 真正用上的值」，结果落成系统气泡；按钮点下先变暗，气泡到达再恢复。
- 展开态胶囊衬底改为 `#17324f`（与「收藏/历史」一致）。

### Changed — 感官模式四档可持久化

- `mode` 现在允许 `audio` / `none` 写进 `see-now.json`；`watch` 显式看画面时 `none→vision`、`audio→both`，只改内存、不写回配置。
- 设置页的「当前感官模式」读 `focus.json` 的真实状态，不再只显示配置值。

### Fixed

- 设置卡被主窗 800ms 顶置看门狗盖住（表现为「点开只闪一下就不见」）。
- 设置卡 canvas 与 Toplevel 双绑 `<Button-1>`，一次点击跑两遍、看起来只能在两档间跳。
- 游戏模式开关只写配置、界面不刷新：`FOCUS_LIVE` 是类属性，方法里裸引用触发 `NameError`，被 `except Exception: pass` 吞掉。
- `readJson` 不剥 BOM：PowerShell 5.1 写出的 `see-window.json` 会让整份配置被静默忽略。
- 开窗前只探 `tkinter`：缺 `mss` 时 `window.py` 弹出阻塞 MessageBox，被 700ms 存活判定当成「开窗成功」、不再换候选；现在四个包（tkinter/mss/numpy/PIL）都探，并且开窗后 20 秒内只认 pid（启动期没有心跳不算死）。
- 积分阈值跟着采集 fps 漂：8fps（按窗口抓）阈值低 1/3，同样素材多留 33% 的帧；现在钉在基准 12fps（`INTEGRAL_BASE_FPS`）。
- 设置页的「清晰度」以前宿主根本不读——`tuning` 不解析 `quality`、`watch` 默认写死 `null`；现在由 `defaultQuality` 生效。

### Notes

- `pyaudiowpatch` / `mss` 会随 DSH 托管 runtime 的整体替换丢失（2026-11-19 实测过一次）；建议把 `listenPython` 指到独立 venv，别依赖托管 runtime。
- `node --test`：328 项，325 通过 / 0 失败 / 3 跳过（OCR 等环境依赖）。

## [0.1.1-more.15] - 2026-11-17

### Changed — `see_now` 的契约压掉 49%（12,072 → 6,122 字符，≈3,909 → ≈2,251 token）

这份定义每一步都在宿主的工具前缀里重发。按 345 个会话 / 43,333 步的历史折算，
它的前缀成本约 ¥9.4；压到现在的体积后约 ¥5.4（`SPEC_BUDGET_CHARS` 挡住了回涨）。
（本版后来又加了"按窗口抓"的说明，所以比最早那稿 5,707 字符多了 400 多。）

- 删掉的是**论证性长文**：`pace` 的射击游戏帧数对照与 `cutAbs` 的 F1 数字、`region` 的
  逐档 token 细账、`quality` 的像素表 —— 改成定性判据，实测数据留在 docs/README。
- 删掉重复：`say` 的「一次 2–3 句」原本在 description 和参数里各写一遍；带日期的
  引用标注（「2026-11-06」这类）删掉，规则本身保留。
- 保留的是**决策点**：`say` 是当时唯一被看见/听见的通道、阻塞调用就是停顿、读不清要升档
  而不是猜、台词是机转、看视频走 `bilibili`。
- 每个参数补上 `default`（宿主只当注释，但省掉「默认 300」这类句子），
  `action` / `pace` / `quality` / `source` 补上 `enum`。

### Fixed — 三个参数「用了但没声明」

- `read`（`action:"bloodbar"` 里读一次比例）在 `index.js` 里读、在 `action` 的散文里教模型传，
  却没在 `parameters` 里声明。宿主不拒未声明参数（编译出的参数对象没有
  `additionalProperties:false`），所以它靠散文活着 —— 描述一压缩就会断。现在正式声明。
- `keep`（等价 `task`）和 `t0`（等价 `since`）是没有任何文档的别名，直接删掉读取：
  唤醒文案里给的一直是 `since`，没有东西在传 `t0`。
- `lift` 在 description 和唤醒文案里都有，却不在 `action` 的取值列表里；`index.js`
  认不出动作时的提示也只列了 5 个值。现在 `ACTION_VALUES` 一个真源，三处共用。
  新增 `test/tool-spec.test.mjs`：声明必须覆盖 `index.js` 读到的每个参数、
  `action` 每个值都要有分支、`pace`/`quality` 的 enum 必须在 `PACES`/`SIZES` 里、
  以及体积上限。

### Fixed — 血条框好后还在说「P1a 还没接采集」

`action:"bloodbar"` 框完后那句提示是 P1a 时期的，P1b/P2 早就接上了采集。改成
「进仅监听后每秒读一次，读数在唤醒文案和 `status` 里；要当场读就传 `read:true`」。

### Docs — README 减重：机制细节搬进 docs

README 从 680 行 / 39.3 KB 收到 493 行 / 31.5 KB，同时补上原本没有的两节（字幕带、血条）。

- 搬走：变化分的两条判据与守卫细节、黑听抬头的落地方式与留底环、听声音的延迟拆解与调参、
  token 成本口径 → `docs/机制.md`；采集开销、变化分刻度、macOS 开发期记录 → `docs/实测.md`。
- 合并重复：三处平台状态（适用范围 / 平台表 / 已知限制）、两处 License 各合成一处；
  「维护状态与上游关系」从开头挪到文末，长论证指向 `docs/决策记录.md`。
- 参数表补齐 `lift` / `preset` / `task` / `mode` / `read` 这些此前只写在工具 schema 里的项。
- 顺带改正：`source` 原来写成 `{kind:"obs"}` 对象（工具只吃字符串），`quality` 的分辨率。

### Changed — 血条框选明说「框自己角色那条常驻血条」

以前框血条时只说「别把数字、图标、队友血条带进去」，没说是哪一条；而「血条」默认指的是
**自己角色**那条常驻 UI 的条 —— 敌人血条只在交战时出现、位置随目标跳，框它得到的是忽有忽无的读数，
`gone` 会频繁触发。现在三处一起改：

- 取框窗顶部提示按用途变：框血条时显示「框住你自己角色那条常驻血条（不是敌人血条）」，
  框整屏仍是原来的文案。机制是 `DSH_PICK_HINT`（`pick_region.py` 读环境变量，不传就走默认）。
- 框完的结果文案、`action:"bloodbar"` 的参数说明、README 与 `docs/机制.md` 都补上这条口径。

### Fixed — 示例里不再写死某个游戏的窗口标题

`window` 参数的说明原来举例 `"云·鸣潮"`，于是模型会把它当成"该填的值"、在对话里照着说 ——
换台机器、不玩这个游戏的人读到的是一条与己无关的默认。现在：

- 说明里先写清**默认按屏幕抓**，`window` 只在确实要按窗口抓时才传，填「窗口标题里的一段」；
- `py/wgc_capture.py` 的用法示例同样换成占位符。

默认值没变（`window` 缺省为 null = 抓屏幕），变的只是示例与措辞。

### Docs — 写清 WGC 什么时候该开（血条优先按窗口抓；字幕条不改引擎）

- 血条的 `window` 参数原来只说"被遮挡也读得到"，读起来像可选的高级选项；实际全屏游戏里
  悬浮窗一压上去，按屏幕抓（`gdigrab`）读到的就是压上去的那块。现在写明：**优先按窗口抓**，
  WGC 抓窗口自己的表面，遮挡和拖动都不影响；窗口最小化、D3D 独占全屏抓不到。
- 字幕带 `preset` 补一句它**不改采集引擎**：仍是屏幕像素，条带被压住就只看到遮挡物，
  要稳得把悬浮窗拖开。`watch` 目前没有窗口源（WGC 只接在血条那一路）。

### Added — `watch` 也能按窗口抓：`source:"window"` + `window:"<标题里的一段>"`

以前 WGC 只接在血条那一路，看画面只能抓屏幕 —— 窗口化打游戏、时不时切到聊天窗的话，
抓到的是挡住游戏的那个窗口。现在主路也能按窗口抓（口径按 2026-11-17 定的）：

- **窗口化 / 被遮挡** → 走 WGC，抓窗口自己的表面；
- **最小化** → **不抓**。窗口停止渲染，WGC 只能等到超时；sidecar 的 `--check` 先探
  `IsIconic`，探到就直接报「最小化了」，连会话都不建；
- **D3D 独占全屏** → **改抓屏幕**。WGC 在独占全屏下会话能建、一帧不来，判不出来，
  所以用首帧超时兜底：6 秒没帧就切回屏幕抓，结果里说明「已改抓屏幕」；
- **这一路管线跑 10fps**（屏幕源仍是 12）：整窗缩放（1922×1126 → 798×450）用 PIL 的 BOX，
  约 67ms/帧。三组实测：侧车单跑 12.0 帧/秒、插件里带血条同窗口 9.5、只留画面 10.9 ——
  取 12 会在插件里差 ~8%（`t = i/fps` 按名义值算）。`dtFrames` 与 fps 同值；
- sidecar 改成**定频发射**：WGC 回调只登记最新帧（限频拷贝），另起线程按截止时间每 `1/fps`
  秒输出一帧（没更新就重复上一帧，重复帧的变化分接近 0 = "没变"）；
- 缩放优先用 PIL（C 实现），没装 Pillow 才退回 numpy 的面积平均（正确但每帧 ~700ms）；
  4K 源（3840×2160，游戏全屏时的窗口尺寸）另走三条优化：`frombuffer` 代替 `frombytes`、
  大倍率先最近邻再 BOX、回调里直接缩放（不复制整帧）—— 吐帧从 ~5fps 提到 ~9.5fps；
- `region` 现在也能叠在窗口源上（仍按屏幕物理像素写，sidecar 按窗口当前 rect 换算）。

新增 `test/window-source.test.mjs`：入口造源（缺标题 / `"off"` / 未知 source / region 配对）、
探针那行 JSON 的解析（正常 / 最小化 / 坏行）、sidecar 命令行拼装（钩子只在要求时才带）。
真机验证走 `py/wgc_capture.py --check`，以及 `--stats` 下的两组数
（`emitted` = 侧车吐帧频率，`calls` = 窗口真实更新次数）—— 12fps 请求实测 72 帧/6 秒、起手 1.2 秒。

**回退路径已实测**：sidecar 的 `--drop-frames` 钩子（建会话、一帧不吐，等价于独占全屏的表现）
让「首帧超时 → 改抓屏幕」真跑了一遍 —— 11 秒后 `source.kind` 变成 `screen`、画面继续出帧，
结果里带「按窗口抓 6 秒没拿到帧（多半是 D3D 独占全屏），已自动改抓屏幕」。

### Changed — 术语：不再写「三人队」

「血条为什么只报告不叫醒」原来写的是「鸣潮三人队，切人/奶妈/免死……」—— 不玩这个游戏的人
既看不懂，也看不出为什么偏偏是三个人。改成「一个人操控多个角色、战斗中随时把另一个切到前台
作战」这种按机制描述的说法，README 与 `loop.js` 的注释一起改。

## [0.1.1-more.14] - 2026-11-17

### Fixed — 黑听唤醒文案把「300 字」说成「最近十分钟」

`lift/pool.js` 的 `summary()` 以前从最新一句往回装到 300 字，越靠近现在的越可能留下；
唤醒文案却写「最近十分钟的台词」—— 话密时 300 字只装得下最后几十秒，标签在谎报跨度
（下游评估 §1「可借鉴经验」第 3 条指的就是这个）。

- 摘要改成**按时间铺开取代表句**：全装得下就全留；装不下就在**有台词的那一段**上分箱，
  每箱取离中点最近的一句，首尾必留；预算仍是 300 字硬上限。
- 新增 `summaryDetail()`：一并给出 `from`/`to`（实际覆盖的第一句/最后一句）、
  `lines`（摘了几句）、`speech`（窗口内共几句）。
- 唤醒文案改成「最近十分钟的台词（实际覆盖 08:00:10–08:02:30，12 句，窗口内共 40 句）」；
  窗口里没有台词时明说「只有声音/环境音」，不再留一个空行。
- 单测补齐：首尾必在、实际跨度不等于窗口起点、只有声音没有台词、极短预算。

### Changed — `install-dev` 补安全三件套（下游评估 §2）

原来是「先 `rm` 整个目录、再 `cp`」：中途失败会留下半份插件；`--check` 也只有「装了/没装」，
版本不一致、目录残缺、别人的同名包全靠人眼分辨。

- **原子替换**：先 `cp` 到 `node_modules/dsh-see-now-more.staging-*`，再把旧目录改名为
  `.trash-*`、stage 改名为正式目录；失败把旧目录改回来、stage 清掉。中途失败不再毁掉
  正在跑的那份。
- **包外备份**：替换前把旧副本整体复制到 `$DSH_HOME/backups/dsh-see-now-more/<时间戳>/`
  （带 `meta.json`，保留最近 3 份）——`node_modules` 被清也不会带走它。
- **五态检测**（新 `scripts/install-state.mjs`，纯函数 + 单测）：`absent / foreign / broken /
  stale / current`；`--check` 直接打印状态，遇到 `foreign` 拒绝覆盖（exit 2），残留的
  staging/trash 会列出来，重跑安装时清掉。
- 已查：本机 profile 副本不是 pnpm store 硬链接（整目录 `cp`），「写穿 store」不适用。

验收：临时 profile 上跑过首次安装 / 二次安装（备份）/ stale / foreign 拒绝 / broken /
残留目录 / 重装修复；`install-state` 单测覆盖五态与 `expectedName`。

### Added — `state().capabilities`：六个固定状态 + status 一行（下游评估 §1 #4）

以前每个能力自己发明词：`enabled` / `ok` / `available` / `ready` / `why` / `stale` / 没在采……
单看某个字段要猜「现在能不能用、为什么」。现在归成一套：

- 新 `src/capability.js`：`ready / degraded / disabled / unavailable / pending / skipped`，
  按能力从已有字段映射（视觉 / 听觉 / 留底 / 血条 / 数字识别 / 悬浮窗）；纯函数 + 单测。
- `runner.status().capabilities` 每个能力只报一个词 + 一句原因。
- `see_now status` 加一行：
  `能力：视觉 ready · 听觉 ready · 留底 disabled · 血条 disabled · 数字 skipped · 窗 ready`；
  ready 不带原因，非 ready 的原因截到 40 字。
- 血条没框时数字识别是 `skipped` 而不是 `unavailable` —— 这不是「依赖坏了」，
  不该让人去重装一个本来没问题的包（2026-11-16 误报过一次）。
- **没在仅监听时**留底/血条是 `disabled`（而不是 `pending`「正在起」）：`liftStatus` /
  `bloodbarStatus` 补 `wanted`；数字识别随之 `skipped`。2026-11-17 重启后第一次 status
  踩到「明明没在听，却显示正在起」。

### Fixed — 窗口进程没了，status 还写「显示中」

用户手动关掉悬浮窗后，`windowLine()` 仍按 `hidden` 配置拼出「显示中」——`hidden` 只是
配置里的可见性，进程退出后没有意义。现在：
- 进程不在 → 「没在跑」；
- 进程在但心跳过期 → 「进程在但没在画（心跳过期）」；
- 只有进程活着 + 心跳新鲜，才可能出现「显示中」或「藏起来的」。

### Added — 10 分钟低清留底：跨 30 秒也能回看（下游评估 §1 #1）

30 秒缓冲是裸 RGB（800×450×3 ≈ 1 MB/帧），10 分钟 ≈ 309 MB，直接加大不现实。
另起一条**磁盘低清环**：

- 新 `src/lift/archive.js`：每 5 秒留一帧、长边 480 的 PNG（10 分钟约 120 帧；实测
  480×270 约 150 KB/帧，十几 MB，看画面复杂度），按天分目录，`frames.jsonl` 当目录；
  PNG 与索引都 **tmp → rename**，崩溃不会留下半个索引。
- 30 秒精确缓冲不动；`framePng(t0)` 在缓冲滑走后回退到低清环，返回
  `degraded:'archive-low-res'` —— 调用方必须知道这是低清，不许假装和精确帧一样。
- `see_now({action:"lift"})` 的文案会写「10 分钟低清留底，长边 480」；`status().lift.archive`
  给帧数 / 跨度 / 体积；开始看画面或收工时 `clear`，上一场的帧不冒充现在。
- 单测：5 秒节流、长边 480、PNG 尺寸、索引正序、回取容差、10 分钟淘汰、clear，以及 runner
  里「31 秒后缓冲淘汰 → 回退低清」的整条链路。

## [0.1.1-more.13] - 2026-11-17

### Added — 覆盖率账按分钟落盘；第一次能算出「漏抬 / 误抬」

以前只有内存里最近 2000 段（十几分钟）的账，DSH 一关就没了，复盘一局/一天时
「漏抬那一刻到底听没听见」答不上来。

- `src/coverage-ledger.js`：一段音频 → 按**本地分钟**拆行（跨分钟按时间比例拆两行），
  每行是增量 `{day, minute, sentSec, speechSec, textSec, emptySegs, segs}`，追加到
  `~/.dsh/see-now/coverage/<YYYY-MM-DD>.jsonl`；同一分钟可以有多行，读的人求和。
  **增量而不是累计快照**：重启/重试/崩溃都幂等，不用回读旧账。
- `listen.js` 在 `covEntries.push` 处顺手落盘（**没出字的段也写**，那才是「像说话没字」的原料）；
  写失败只记一次日志、绝不抛 —— 账坏了不能让听停掉。
- `scripts/coverage.mjs --ledger [--minutes N] [--json]`：每 5 分钟一段 + 全天合计，
  并读 `lift/<日期>/log.jsonl` 对齐：同一分钟「有字却没抬」= 漏抬候选，
  「抬了但那分钟没出字」= 误抬候选；台账里没有的分钟（比如台账刚上线）单列、不判误抬。
- 归属分钟用**这段音频的开始时刻**（不是转写完的时刻）：转写晚约 1 秒，按完成时刻分桶
  会把 10:00:00 说的话记进 10:00:01，跨分钟时与 lift 的 `wall` 错开。
- **`speechSec: 0` 与「没回传」分开**（2026-11-17 重启后第一次真跑踩到）：服务端 VAD 判
  「这段没人说话」会回 `duration: 0`；以前 `httpTranscriber` 把它折成 `null`，`listen.js`
  再拿段长兜底 —— 纯 BGM 的 6 秒段于是被记成「语音 6 秒、像说话没字」，status 的覆盖率
  被刷成 0%（实测 60 秒 / 10 段全是音乐）。现在 0 原样保留：不进覆盖率分母、不算
  「像说话没字」；只有字段缺失（宿主转写器那种）才退回段长。`--ledger` 在「有段但语音 0 秒」
  时会明说「VAD 判所有段都没人说话」，不让人误读成采集坏了。

验收：新增 `test/coverage-ledger.test.mjs`（分分钟/跨分钟/落盘读取/坏行/写失败/对齐/
`createListener().drain()` 真跑一遍），全量测试通过。落盘要 `node scripts/install-dev.mjs`
＋重启 DSH 之后才开始写。

## [0.1.1-more.12] - 2026-11-16

### Fixed — 标题栏那颗点跟下面那行字不同色（用户实报）

现象：左上角的点还是**橙色**（仅开启视觉），分割线下面那行已经写着灰色「未启用感官聚焦」。
两张状态都出自同一个 `_focus_info()`，所以这纯是**刷新时机**的问题。

根因：`_draw_focus_line()` 里有一句 `self._focus_label = label`，而它会从**两个地方**被调 ——
`_poll_chat`（250ms）和 `_layout()`（聊天流重排时）。`_layout()` 走完把 `_focus_label`
更新成了新值，于是 `_poll_chat` 里那句「标签变了才重画」永远判 false，标题栏的点再也不刷新。
另一条同源路径：窗口藏着的时候 `_draw_focus_line()` 早退（只记标签不画），重新显示时
没人补画。

修法两条，都是"谁画这行，谁把点一起刷"：

- `_draw_focus_line()` 收尾调 `_refresh_header()` —— 点和字由**同一次读盘**决定，不可能再分叉；
- `_sync_visible()` 重新显示时补一次 `_draw_focus_line()`（藏起来期间错过的状态变化补上）。

验收：冷启窗口后逐像素数颜色 —— 标题栏带（y 20–58）与焦点行带（y 76–106）都只剩
`#8e9db2`（61 / 448 像素），橙色 `#ffa63d` 两处都是 0；改之前是上橙下灰。

## [0.1.1-more.11] - 2026-11-16

### Fixed — 隐藏之后窗口还在空转（`window.py` 本地补丁）

上游 0.2.4 的社区实报：**状态位早就是「关」，窗口还在全速抓屏，4 秒吃掉 5 秒的 CPU**。

**本机实测的病因和上游不一样，写在这里免得下次照抄**：我们这份 `window.py` 的
`self._plain = True` 是**硬编码**的（`window.py:913`，2026-11-05 为"不抓屏、纯色面板"改的），
所以 `_work()` 里那条 `mss` 分支根本不会跑 —— 抓屏这条在我们这里**本来就没开着**。
真正在空转的是 250Hz 主循环（`INTERVAL_MS = 4`）：窗口藏起来之后没人贴图，它照样每 4ms
醒一次做心跳 / 清理节流 / 绑定会话检查。

实测（同一进程、静态桌面、10 秒窗口）：

| | 改之前 | 改之后 |
|---|---|---|
| 窗口可见 | 1.25s CPU / 10s（≈13% 一个核） | 1.25s（不变，画面要贴） |
| 隐藏 | **1.33s**（和可见一样，等于没关） | **0.17s**（≈1.7%） |

两处改动：

1. `_tick()` 开头：`self._hidden` 时主循环从 4ms 放到 100ms 再返回。`_poll_chat` 是另一条
   独立链（250ms），读协议、读配置、检测"重新显示"、弹通知都不受影响。
2. `_work()` 的 `plain` 与 `mss` 两个分支都加第三道闸 `self._hidden`（隐藏期间 0.2 秒一拍）。
   `plain` 是当前真正在走的那条；`mss` 现在是**防御性**的 —— 哪天把 `_plain` 改回 live 玻璃，
   这道闸就接管。

顺带留两行现场证据（都只打一次，不刷日志）：`[work] start plain=… hidden=…`，以及
隐藏/恢复翻转时的 `[work] hidden → 暂停抓屏` / `[work] visible → 恢复抓屏`。

> **这是手改的生成文件**：`examples/floating-chat/window.py` 由 `scripts/sync-window.mjs`
> 从上游 `dsh-watch-together` 生成，文件头写着「请勿手改」。下次同步会覆盖掉这段，
> 届时要么跟着上游走（他们 0.2.4 的修法是隐藏时 `_stop_worker()`、恢复时 `_start_worker()`），
> 要么把这两处闸再补回来。上游那份已经拆成 `glass_*.py` 多文件（1920 行），
> 我们这份还是单体版（9900+ 行）——**不能直接换文件**，只能手工搬改动。

### Fixed — 用户在主窗口说话，不算「人在」（上游 #69）

常驻循环只盯悬浮窗那条 `chat.jsonl`：用户切回 DSH 主聊天窗跟 agent 聊十几分钟，
它一个字都看不见，照样按「连续 N 次叫醒没人理」收工 —— 采集停了、人还在看，
agent 却被反复空叫醒。

- 新增 `src/human.js` 的 `isHumanMessage(event)`：只认 `user/message` 且
  `source.kind` 是 `user` / `action-cards`。**`see-now` 明确排除** —— 那是本插件自己的
  叫醒 / 提词（`timer.js` 的 `userMessage()`），把它当成人说话会让
  `wakesSinceUser` 永远归零、兜底线等于没写（比不修更糟）。
- `loop.js` 新增 `noteUserSpoke(sid)`：把 `lastUserAt` / `lastUserSpokeAt` 一起刷新、
  `wakesSinceUser` 归零；**只续循环自己的投递目标**（别的会话里的对话不给这条命续命）。
- `index.js` 的 `session/event` 钩子里调用；`let loop` 的声明**挪到钩子之前** ——
  钩子注册完就可能被触发，晚声明会撞 TDZ。

`test/human-message.test.mjs` 5 条：两种人类 kind 认、`see-now` 不认（反向也认得出）、
其它 kind 与缺 `source` 一律不认、类型不对不认、字段在顶层也认、缺形状不抛。

**补了两条可观测证据**（原来的 `log()` 只进宿主 logger，桌面版**不落盘、谁都看不到**，
所以"修好了没有"当时无从验证）：

- `lift/debug.log`：每次成功叫醒写 `叫醒 #N（本轮连续 N 次没人理）`；每次人类开口写
  `续命 sid=… 清零 N 次空叫醒`；被会话过滤时写 `续命跳过 sid=…（本循环=…）`。
- `status` 的收工线一行加 `（本轮已 N 次）`。

2026-11-16 22:48 实测（新版本、视听都开、屏幕有台词）：

```text
14:48:06.094  叫醒 #1（本轮连续 1 次没人理）
14:48:42.468  续命 sid=f08564d2 清零 1 次空叫醒     ← 用户在主窗打了「打字」
```

之后 `status` 显示「收工线：连续 24 次叫醒没人理（本轮已 0 次）」——
① 人类消息触发清零、② 叫醒本身不触发（两条时间点对得上）、③ 清零发生在发言之后，三条判据全过。

## [0.1.1-more.10] - 2026-11-16

### Changed — 排布默认一格都不裁（`stretch: 0`），并把它做成配置

`pack.solve` 的 `stretch`（0.3）从来不只是「拉伸」：它把一行的格子拉成等高带，
渲染时 `coverIntoAt` 按短边铺满、长边居中裁掉 —— 最宽格**上下各裁 23%**、最窄格
**左右各裁 23%**。裁多少、往哪边裁由当行的档位组合决定，**图上没有任何标记**，
模型看不见自己丢了边缘。这跟上游 `dsh-see-now` 0.2.4 的取舍是同一件事
（他们把默认改成 `maxCrop: 0`），我们这边同步。

本机实测（新增 `scripts/pack-crop-curve.mjs`，4 种密度画像 × 4 档，每格 150 条序列）：

| 画像 | `stretch` | 帧/张 | 平均裁 | 最大裁 | 有裁的格子 |
|---|---|---|---|---|---|
| 静态（全 1 档） | 0 / 0.3 | 4.00 / 4.00 | 0% / 0% | 0% / 0% | 0% / 0% |
| 一般（1–3 档） | 0 / 0.3 | 4.65 / **5.20** | 0% / 5.0% | 0% / 22.8% | 0% / 30% |
| 快（1–8 档） | 0 / 0.3 | 7.72 / **8.66** | 0% / 8.7% | 0% / 23.1% | 0% / 68% |

两件事值得记住：

- **静态场景一秒不差**：全 1 档时任何 `stretch` 都是 4.00 帧/张、0% 裁切 —— 看视频、
  挂机那类用法不受影响，只有快剪 / 游戏战斗这种多档混排才真的差。
- **兑换率是线性的**：1% 均匀裁切换 1.3~2.4% 帧/张。快场景多 11% 张数 ≈ 每小时多几 k
  token（¥ 到分以下），**所以这不是省钱决策，是"要不要悄悄丢边缘"的决策**。

配套：

- `pack.js`：`DEFAULT_STRETCH` 改 0，新增 `STRETCH_MAX = 0.3`（配置上限 = 老默认）。
- `pipeline.js`：`DEFAULTS.stretch = 0`；四处 `solve` / `splitOneBin` 都显式传
  `o.stretch`（**必须同源**，两处几何不一致会造出"DP 以为没裁、渲染裁了 23%"的图）。
- `runner.js` / `index.js`：`packStretch` 从 `~/.dsh/see-now.json` 一路带进管线，
  显式传 `opts.stretch` 时以调用方为准（`scripts/sim.mjs` 做 A/B 用）。
- `tuning.js`：`packStretch` 默认 0，夹在 0–0.3；写 `30` / `-0.1` / `"abc"` 这种
  一律退回默认并记一条 warn（把百分比当小数是很自然的手滑）。

要回老行为就写 `{"packStretch": 0.2}`（0.3 = 完全老行为）。

`test/pack-stretch.test.mjs` 五条：默认每格必须是正方形、0.3 会裁且单格上限 23%、
裁切不许丢帧、全 1 档任何档位都不裁、配置读入与越界告警。

## [0.1.1-more.9] - 2026-11-16

### Fixed — 比例法低血时把数字当填充（`band` 模式重写）

`ratioFromPixels(mode:"band")` 原来先找「最亮的一行」当条带。低血时条变暗红、白字数字
比条更亮，条带落在数字上、数字列成了填充 —— 真机 `4.3%` 读成 **11%**、`4%` 读成 **25%**。

现在三件事一起改：

- **条带**按「左端亮 / 右端暗」的横向对比定，两端的窗口都按框宽取比例、不写死像素；
  满血白条没有横向对比时，退回「左端相对最亮行」。
- **填充**按左端填充色找连续列：先用「离填充色足够近」粗分，再从填充右侧找一段平坦的
  未填充背景色，最后用「离填充色比离背景色更近」细分。判定用**列内填充分数 + 短窗口中位数**，
  所以中央菱形 / 分段刻度这类 2–3 列孤立标记跨得过去，而数字后半截那种
  「一半列有白字、一半列是暗底」的纹理接不回去。
- **分母改成条自己的宽度**（回归集暴露出来的第二个错）：框里常带着右端 `Lv.90` 装饰
  （真机框 421px、条只有 ~333px），拿框宽当分母会把 62% 读成 49%、满血读成 79%。
  现在从右往左找「连续 10 列都接近未填充背景色」的一段，它的右端就是条尾；
  填充后面直接是装饰/底板时按满条算。
- 旧的亮色端点法保留为**兜底**（新法认不出填充时才接管，避免把亮条读回 0）。

回归（`test/fixtures/ratio-samples/`，7 帧真机 + 真值表，验收 ≤3 点）：

| 帧 | 真值 | 修复后 | 误差 |
|---|---|---|---|
| `2798-17638.png` / `-b` | 15.9% | 14.8 / 14.6% | 1.1 / 1.3 |
| `2494-17638.png` | 14.1% | 12.3% | 1.8 |
| `4177-16100.png` | 25.9% | 24.9% | 1.0 |
| `10974-17638.png` | 62.2% | 62.6% | 0.4 |
| `22515-22515.png` | 100% | 100.0% | 0.0 |

`unknown.png` 真值未记录，只做负例（不许报 gone）；它读 51.2%，和同帧印的
`9148/17638 = 51.9%` 对得上，但**没进验收**。新增 `test/bloodbar-ratio-fixtures.test.mjs`
（自带最小 PNG 解码器 `test/png-decode.mjs`，不引依赖）。

### 已知边界（这轮新量到的）

- 95% 以上的条：未填充段不足 10 列，条尾扫描会回落到填充端点，可能报成 100%（误差 ≤5 点）。
- 条背景本身是高饱和色（不是灰/黑）时，「填充后面是底板 → 按满条算」的判据会误判；
  换游戏要先拿 `ratio-samples` 同款真值帧回归一次。

## [0.1.1-more.8] - 2026-11-16

### Added — 血条数字识别（OCR）：读数从「比例」升级成「当前/最大」

像素法在低血时会读错——条从白变暗红，`V≥0.55` 的亮色门槛把它当背景；数字白字又抢端点。
2026-11-16 实测同一帧：屏幕 `882/20725 = 4.3%`，比例法给 **11%**。

现在同一帧再认一次数字（Windows.Media.Ocr，常驻 Python sidecar，实测 12–92ms/帧）：

- **数字优先、比例兜底**：认出来就写 `血条 16%（2798/17638）`，阈值判断也按数字走；
  读不出数字（`no-digits`）时照旧只报比例，不编。同一帧的比例与数字进同一条轨迹点。
- **`read:true` 单次读也带数字**，并在同一行里同时给出「比例法 N%」——两条读数可对照。
- **预处理**：4× Lanczos + 240px 黑底画布。16px 条直接放大 2–8× 都是 0 行；
  3× 丢一位、6× 带噪声（这是这轮唯一真卡住的地方，别再"简化"掉画布高度）。
- **失败不拖垮采集**：OCR 起不来（没装 winrt / 没有中文识别器）只记 `status().bloodbar.ocr.why`，
  比例照报；`status` 的血条行会写「OCR 不可用」。

### Fixed — `status` 把「OCR 未启动」误报成「OCR 不可用」

重启后第一次 `status` 时血条采集还没起，`bloodbar.ocr.ok` 自然是 false，于是血条行写了
「OCR 不可用（缺 winrt）」—— 用户会照着去重装一个其实装好的包。
现在分开两件事：`available`（依赖能不能用，探针）与 `ok`（这一路此刻在不在跑），
只有 `available:false` 才提示缺依赖。

### Fixed — 数字被切掉首尾（`2798/17638` 读成 `98/1763`）

画布宽度原来正好等于条宽，数字贴着 crop 边界时 OCR 会吃掉首尾字符，于是读出一个
「合法但错」的百分比（5.6% 当 15% 报）。现在**左右各留 60px 黑边**（4× 放大后），
`2798/17638`、`4177/16100` 都读对。上下留白给行检测、左右留白给首尾字符，两处都不能省。

### Added — 多极性重试：plain → sharp → invert

血条数字的极性随血量翻转（暗底上是白字、亮条上是深色描边字、挤在一起时笔画粘连），
单一预处理必然丢一种。现在同一帧按「原图 → 锐化（UnsharpMask 2/150）→ 反色」依次试，
**认出合法数字就停**；`pre` 字段写明是哪一路认出来的。实测 36% 那帧原图读不出、
锐化后读出 `4177/16100`。最坏 3 次约 80ms，1 fps 无感。

### 已知边界 — 数字跨在填充边界上时读不出

血量中等时（约 40%），`9148/17638` 这类数字一半压在白条上（深字描边）、一半压在暗底上
（白字），单一阈值救不了；反色 / 边缘 / 局部反差 / 膨胀全试过（2026-11-16 真机）。
**低血（数字完整落在暗底上）能读对**，那正是比例法开始失准的区间；中高血退回比例，
那时亮条本来就准。读不出就标 `no-digits`，不编。

### 依赖（DSH 升级后要重装，别再当新鲜事）

`winrt-runtime` + `winrt-Windows.{Media.Ocr,Graphics.Imaging,Storage,Storage.Streams,Globalization,Foundation,Foundation.Collections}`
装进 **DSH 的 runtime python**（与 `windows-capture` 同一个坑）。`status` 的 OCR 行就是自检入口。

## [0.1.1-more.7] - 2026-11-11

### Added — 黑听抬头四档闭环（警觉 / 瞥 / 看 / 追）+ 按台词取帧（P2-A + P2-B）

黑听（只开耳朵）以前只有两档：强命中**一律叫醒**（贵一档），弱命中**连记录都没有**。
现在按「值不值得打扰」分四档，安静看片时可以完全不花 token：

- **警觉**：弱命中只记账（`lift.jsonl` 一行），不取帧、不叫醒、不进窗。5 分钟内累计 3 次
  自动升一次「瞥」（蓄水池，取第 3 声那一刻的帧）；
- **瞥**（默认）：强命中取「那句话那一刻」的一帧 → PNG 落盘 3 天 + 窗内一行 meta，**不叫醒**；
- **看**：同一触发，但最近 5 分钟有活跃对话（用户说过话，或模型上一回合刚结束）→ 叫醒模型，
  唤醒里带时间码、那句台词和近十分钟的池子摘要；
- **追**：只能模型在「看」之后自己调 `watch`，插件不替它发起（`lift.jsonl` 记 `chase`）；
- **回落**：抬头后 `holdSec`（默认 15 秒）安静**且画面不动**才回警觉；判「画面不动」用缓冲里
  最近两帧的像素差，不是「没新台词」（纯音乐里静音但画面在动，按台词判就是错的）；
- **可关**：`see-now.json` 写 `{"lift":{"enabled":false}}` 一键全关，`status` 里连档位行都没有；
  基线可设 `alarm`（最省：有人说话也只瞥一眼、永不叫醒）。

配套：

- **留底环形缓冲**（P2-A）：仅监听时按 0.5 fps 留最近 30 秒（≈16 MB，只在内存），
  `runner.frameAt(t0)` 按台词时间戳取帧；`see_now({action:"lift", since})` 给模型取「那一刻」的单帧图，
  缓冲里没有就**明说没了**，不拿当前帧冒充；
- `status` 多一行「档位 / 今日 警觉 N · 瞥 N · 看 N」（从 `lift.jsonl` 现算，重启不丢）；
- 叫醒加了 10 秒超时：`sessions.flush()` 会等当前回合落定，模型跑长回合时能把钟卡住
  （黑听的表现就是"活着但不动"），超时只记一行、不算叫醒失败。

### Fixed

- `lift.jsonl` 把「没取到帧」写成 `frameAt:0`（`Number(null) === 0`），应为 `null`；
- `lift/debug.log` 的诊断账补全：心跳带 `lines=N` / `asr-err=`（分清"钟停了"还是"转写没出句"），
  有整句却没命中时记前 40 字（分清"转写错"还是"词表漏"），每次叫醒记一行结果。

## [0.1.1-more.6] - 2026-11-10

### Fixed — `source:"file"` 的 path 能拼出协议 URL（移植上游 `0.2.2` / PR #66）

`path` 是模型能填的参数，以前原样拼进 `ffmpeg -i`：填 `http://…` / `tcp://…` / `concat:…`
时 ffmpeg 真的会去连（那是协议前缀）。

- 入口只收**本机文件的绝对路径**：绝对、存在、普通文件，否则报一句能照做的话、不起采集
  （`meta.reason` 从写死的 `bad-region` 改成 `bad-path`）；
- Windows 上两个分隔符开头的一律在 `stat` 之前拒（UNC / `\\?\` / `\\.\`）——
  光 stat 一个 UNC 路径就已经在连网络了；映射成盘符的网络盘不受影响；
- 文件源的 ffmpeg 参数加 `-protocol_whitelist file` 兜底（直接调 `runner` / `spawnFrames`
  的调试脚本也走这里）；
- **兼容变化**：相对路径以前「碰巧能用」（按宿主 cwd 解析，结果不可预期），现在明确被拒；
- 测试 `test/file-source-path.test.mjs` 按上游搬（7 条）；本仓没有 `test/ffmpeg.mjs` 夹具，
  ffmpeg 改走 `binaries.js` 的 `resolveFfmpeg` 自己找。

### 没跟的部分

上游 `0.2.2` 另外三项与本仓无关：自动省略的会话归属（本仓没有 image-offload）、
弹幕推送（本仓窗口没有弹幕）、Linux portal 的 stride 斜切（本仓只有 gdigrab）。

## [0.1.1-more.5] - 2026-11-10

### Added — 标题栏左上角内置悬浮窗入口（原 `dsh-see-now-launcher` 合并进来）

以前「打开悬浮窗」只有一条路：让模型先调一次 `see_now`。窗关了、进程没了、或者被藏起来了，
用户自己想再看到它没有任何入口 —— 那个入口此前是一个**独立的私有包** `dsh-see-now-launcher`，
既没进发布仓，`private: true`，意味着别人装 `dsh-see-now-more` 永远拿不到按钮。

现在入口在本包里，装完就有：

- **Client 半侧** `client.js`：占 `conversation.header.leading`（标题栏最左、标题之前那一格），
  一个 window 图标 + `see-now` 文字，状态文字走 `--dsw-alias-*` token，不 import 任何 Harness
  Client 包。`package.json` 声明 `dsh.client.platform: "web"`。
- **Host 半侧** `src/open-window.js`：注册 `POST /dsh-see-now-window/open`，点一下覆盖三种状态 ——
  没起就拉起、被藏了就取消隐藏、心跳过期（进程卡死）就换一个。顺序**先取消隐藏再开窗**：
  窗口启动时读 `hidden` 标志，带着旧值起来就是「开了但看不见」。
- **Web 载体是可选的**：走 `ctx.inject(['webServer'], …)` 而不是模块级 `inject` —— 没有 Web
  载体的宿主里入口静默跳过，采集、听声音、`see_now` 工具照常，不会因为少一个服务整插件不启动。
- 路由挂在**工具注册成功之后**：装了重复副本时那一份会提前退出，不会再抢同一条路径。

不再需要 `dsh-see-now-launcher`。装了它的 profile 把它从 bundles 与依赖里去掉即可（两个入口
同时存在会并排画两个按钮）。老包里的 client 半侧按自己的包名注册，不会和本包冲突。

## [0.1.1-more.4] - 2026-11-10

### Added — 悬浮窗气泡文字可拖选 + 复制

主窗、回顾页、收藏页的气泡文字现在都能用鼠标拖选，`Ctrl+C` / `Ctrl+Shift+C` / `Ctrl+Insert` 复制；右键菜单在有选区时多一项「复制选中文字」。

- **拖选**：文字行上按下拖动 = 选字；气泡边缘、行间空隙、标题栏照旧拖窗。双击选词、三击选整条、`Shift+点` 扩选、`Esc` / 点空白清选区；拖到视口上下边缘自动滚，长消息展开后能一直选下去。
- **复制**：`Ctrl+C` 同时写纯文本 + HTML 两种格式。纯文本保留原始消息文本（本地图是 `![图片](路径)`，网络图是 URL）；HTML 按「文字 → 图 → 文字」原序内嵌 `file:///` 图片，粘到 Word / 邮件等支持 HTML 的目标才带图。纯文本剪贴板本身带不了位图，这是格式上限。
- **不丢**：选区按「消息 key + 展示文本偏移」存，滚动、缩放、图片加载完重排都不丢；换页 / 展开收回 / 换会话 / 关窗才清。
- **菜单**：原「复制内容」改名「复制全文」；图片右键的「复制」改名「复制图片」；「复制选中文字」只在有选区时出现。
- **回顾 / 收藏**：和主窗同一套偏移与绘制；收藏页跨会话的条目按页面顺序选，`Ctrl+C` 直接接管（那边没有输入框）。主窗焦点在输入栏时 `Ctrl+C` 仍交给输入栏自己。

隔离验收 34 项（主窗 A1–A15 / C1–C3、回顾收藏 H0–H8、文字-图-文字 I1–I4、复制全文 J1），dev 与 `see-now-more` 副本各跑一遍全过。对应本地开发线 `see-now` 第 115 条。

## [0.1.1-more.3] - 2026-11-10

### Added — 亮度归一 + 黑边补偿（移植上游 `a0ff4d5`）

`scorePair` 是绝对差，而门槛 `cutAbs: 12` 是常数 —— 暗场真切点只有约 5 分（永远够不着），
2.39:1 的片子上下黑边又把分数打了 75 折。这一版把分数换算到「参考亮度、无黑边」的刻度上：

- `gain = clamp(REF_V / meanV, 1, 1.85)`，`REF_V = 96`（实测影视素材有效行的 V 均值；
  按老口径 160 算会给出 1.67 倍，等于把 `cutAbs: 12` 的标定整体下调 40%）；
- 黑边按「整窗一直黑」判定（24 帧 ≈ 2 秒），分数再除以 `1 - 黑边占比`；
  占比 > 0.35 视为整段黑场、不补偿；**亮度只算有效行** —— 否则黑边既拉低 gain 又被除一次，补两遍；
- 噪声地板 `raw < 2` 不放大：暗场的编码噪声本来只有 0.00–0.13；
- **亮场是 no-op**：`V ≥ 96` 且无黑边时逐位返回原分数（安全阀，也是回滚线）；
- 开关 `scoreNormalize`（默认开，`~/.dsh/see-now.json` 可关）。关掉 = 完全回到旧行为；
  写成字符串 `"false"` 会按真值误判，所以只认布尔，类型不对会报 warn 并回默认；
- 变化日志多了 `raw` / `gain` / `bar` 三个量，离线标定能分清「门槛低」和「gain 顶上去」；
  `scripts/sim.mjs` 的 `--scoreNormalize=0/1` 可做 A/B；
- 状态行会写明「亮度归一开（暗场/黑边已补偿）」，免得门槛含义变了看不出来。

只影响 `scoreMode: 'abs'`；`mc` 是另一套刻度，不参与归一。测试 `test/score-normalize.test.mjs`。

> **标定出处**：实现对应上游 `a0ff4d5`，但常数（`REF_V = 96`、`GAIN_MAX = 1.85`、
> `NOISE_FLOOR = 2`、亮度只算有效行）来自该提交之后、0.1.4 发布前的标定修正。
> 对照 `a0ff4d5` 的原始 diff 会看到 160 / 3 / 6 —— 那是中间值，不是最终口径。

## [0.1.1-more.2] - 2026-11-10

> **版本号为什么是 `0.1.1-more.2`，以及为什么它排得比 `0.2.0-more.1` 低。**
>
> 本仓代码基线是上游 `v0.1.1`。上一版叫 `0.2.0-more.1`，当时的理由是
> 「版本号 = 上游 0.2.0 基线 + `-more.1`」。但对照代码树，上游 0.2.0 的招牌功能
> 一个都不在（托盘 / 弹幕 / tierCurve / tierMode / 设置页 / 图库 offload / Linux
> portal），这个名义会让人以为跟上了上游。所以改回与代码一致的编号：
> `0.1.1` = 与上游 `v0.1.1` 的分叉基线，`-more.2` = 本仓第 2 个预发布。
>
> 代价是 semver 序变低（`0.1.1-more.2 < 0.2.0-more.1`）。这是**纠正标注，不是回退
> 代码**：功能只增不减；tag / Release 的先后按时间与 commit 看，不看版本序。
> `v0.2.0-more.1` 保留不动，作为历史锚点。

### Added — 采集进程按进程树结束，并用 `listen.pid` 兜底（移植上游 `d2835d1`）

Windows 上 `spawn(python, …)` 拿到的 pid 是 venv 的 launcher，`child.kill()` 只杀它，
真正在录音的基座解释器活着 —— 关窗之后麦克风灯一直亮；而关窗走 `hangUp()` 时
`child` 引用可能已丢，连 pid 都拿不到。

- `listen.py` 启动时把 `{pid, script, at}` 写进 `<audioDir>/listen.pid`，退出时删掉；
- `stop()` 把**内存 pid** 与 **pid 文件**并起来各杀一次；
- `start()` 开工前先扫 pid 文件清孤儿（否则会两根管道同时录音，同一句话转两遍）；
- Windows 上先 `tasklist` 确认映像名含 python 再 `taskkill /T /F`，pid 被复用时不误杀；
  记录超过 6 小时视为不可信。
- 测试 `test/listen-kill.test.mjs`（7 条，用假的 `run` / `kill` 断言发出去的命令）。

## [0.2.0-more.1] - 2026-11-09

> **首个以本仓形式发布的版本。** 版本号 = 上游 `0.2.0` 基线 + `-more.1` 后缀：它既不是上游的
> `0.2.0`，也不打算和上游的版本号对齐。`0.1.1 → 0.2.0` 的主体来自上游，本文件没有逐条记；
> 下面只记**本仓相对上游 `0.2.0` 的改动**。

### Added

- **`INSTALL.md`**：给 AI 读的安装单，从 clone 到重启一条链，含 `install-dev` 的依赖探测。
- **麦克风测试反馈 issue 模板**：麦克风输入至今没在真机上验证过，公开目的之一就是收这条路径的反馈。
- **`showPriceChip` 开关**：悬浮窗底栏的「高峰期 / 半价期」标签可以关掉（默认开）。

### Changed

- **包名 / 插件名 `dsh-see-now` → `dsh-see-now-more`**：不和 npm 上的上游撞车；
  `dsh plugin add dsh-see-now` 装的仍然是上游，不含这里的聊天窗 / 插队 / 历史 / 收藏。
- **去掉 `prepack` 生成链**：`sync:window` 会用上游覆盖 `window.py`，而这里对它改动很大，禁跑这条链。
- **适用范围写死**：Windows 10 + DSH `0.2.2-rc.1`；麦克风输入标注为「完全没测过」。
- **`NOTICE` 明确 fork 关系**：本仓是 SAOS-3624 `dsh-see-now` 的修改版，保留上游版权声明。
- **署名与仓库地址**：作者改 `72NG`，仓库指向 `nacivageer/dsh-see-now-more`，移除上游赞赏码。

### Fixed

- **网络图下不下来时主窗画成空白**：裸 URL 不再当图处理，加 photo 守卫，并按实际排版量兜底。

## [0.1.1] - 2026-11-04

> 为什么跳过 0.1.0：这个版本号在 11-03 14:26 被误发过一次（内容不可用，已标废弃）。
> npm 的规则是「用过的 `package@version` 永远不能再用，即使你已经把它 unpublish」，
> 所以这一版记为 0.1.1。

### Changed — 台词早 1.3 秒出现：长句边说边出字幕

社区反馈"字幕比画面晚 5~10 秒"。拆开量了一遍，**转写本身只要 100~180ms**，
时间全花在"等断句"上：

```
开口 ──等静音 0.35s / 等强切 3.0s──▶ 落盘 ──轮询 200ms──▶ 转写 180ms ──▶ 可读
        └────────────── 这一段占了 90% ──────────────┘
```

实测（本机 paraformer-zh，真实旁白素材）：

| 音频长度 | 转写耗时 |
|---|---|
| 1.0s | 99ms |
| 1.5s | 139ms |
| 2.0s | 158ms |
| 3.0s | 174~181ms |

**等断句的时间是转写本身的 20 倍。** 所以不再等：

- **长句说到 1.8 秒就先转一版**（`live-<t0>.wav`，同名覆盖），整句落盘后用准确结果
  覆盖它。真机实测：快照在开口后 **2.08s** 落盘、整句 3.30s —— **首版字幕提前 1.2 秒**。
- **轮询 200 → 100ms**，净省 100ms。
- 快照是"说了一半"，只在句末加「还在说…」标记，**整句永远盖过快照**：
  `createLineBuffer.upsert()` 按 `t0`（句首墙上时间）认同一句，迟到的快照不许把整句改回去。

**出图前等最多 300ms**（`listener.settle()`）：台词的取数窗口是「上一张图的 wallTo →
这一张的 wallTo」，差几百毫秒没转完的那句会被推到**下一张** —— 那就是十几秒，
而 ASR 本身只有 0.7 秒。**边界效应才是"字幕晚十几秒"的主因之一。**
积压（`seg` ≥ 3 个）时不参与等待，免得拖慢出图。

**顺带修的**

- **本地转写服务自己睡了没人管**：`asr.json` 的 `manage.idleMs` 常配成几秒，视频安静
  一会儿服务就退出，再说话时第一个请求必然失败。旧逻辑要等 3 次失败才拉起（白丢 30 秒
  字幕），现在**第一次失败就 spawn**（不 await、60 秒内不重复拉）。
- `status` 里加了延迟诊断：`上一句开口→可读 X.Xs`、`临时字幕 N 次`。
  以后问"怎么半天不出字幕"直接看这两个数，不用猜。
- 快照转写失败**不静默**了（记一条 log），但**不计入连续失败** —— 它只是"提前给一版"，
  挂了不该把主链路暂停 30 秒。

参数走 `~/.dsh/see-now.json` 的 `listen` 段（改完重开 DSH）：

```json
{ "listen": { "live": true, "liveMin": 1.8, "liveStep": 1.2,
              "silence": 0.35, "maxSeg": 3.0, "pollMs": 100 } }
```

`live:false` 退回纯整句（省一半转写调用）；`liveMin` 别低于 1.2
（1.0 秒的片段实测会丢一半字）。

> ⚠️ **还有一段延迟不归 ASR 管**：一张图覆盖 15 秒（`maxWaitSec`），第 3 秒说的话
> 要等第 15 秒出图时才随图交付 —— 平均 7.5 秒。要更跟得上画面就压 `maxWaitSec`
> 或改用 `pace:"dense"`，代价是 token 按比例涨。

### Performance — 打分快一半、出图快四成，顺手清掉一批死代码

实时链路里最贵的两段都是纯 JS（打分每帧跑、出图每 15 秒跑一次）。这次把里面的
浪费拿回来，**画面逐字节不变**：同一批素材新旧实现输出的 PNG 完全一致，
打分分数逐帧相等。

| 环节（798×450，i9-12900HX） | 改前 | 改后 |
|---|---|---|
| 打分 · 每帧 | 1.84 ms | **0.95 ms**（-48%） |
| 打分 · 静止画面 | 1.30 ms | **0.50 ms**（-62%） |
| 出一张 4 帧图 | 73 ms | **42 ms**（-43%） |
| 出一张 1 帧图 | 62 ms | **39 ms**（-37%） |

> 出图那两行是同一进程内新旧实现交替跑、每次前强制 GC、取 15 次中位数 ——
> 绝对值会被 GC 放大，看比例就好。

**打分（`cuts.js`）**

- `mcStats`：**先测同位置**再扫邻域。旧写法 `dy` 从 `-radius` 开始，radius=4 时
  同位置排在第 41 个，静止画面每格白算 40 次才命中。屏幕最常见的状态就是"没变"，
  这一条单独省掉 90% 的静止帧开销。
- `bgStats`：每个格子原来都 `new [0,0,0]` 一次并调 `TypedArray#sort`
  （2304 格 × 12fps = 每秒 2.7 万个短命数组），改成复用缓冲 + 手写插入排序
  —— m ≤ 8 时插入排序比内建快一倍多。

**出图（`scale.js` / `sheet.js` / `pipeline.js`）**

- 帧**直接缩进画布**（`coverIntoAt`）：不再"每格 alloc 中间缓冲 → coverInto →
  blit 到画布"，一张 4 帧图省掉 4 次 267KB 分配 + 4 次等大拷贝。
- 1×1 / 2×2 内联：`SEAM` 会把"整幅铺一格"变成 797×449 这种差 1 像素的尺寸，
  旧代码让每个像素都进通用平均循环求 1 个点的"平均"（还带一次除法）。
- 轴映射表按 `(源长, 目标长, 裁切长)` 缓存，同一档清晰度的每格尺寸都一样。
- 画布底色从逐像素循环改成 `buf.fill(Buffer)` 一次原生填充。
- 空洞掩码**只在真有空洞时才建**：4 帧 2×2、单帧铺满都覆盖整张画布，扫 36 万像素是白干。
- 音轨条**就地画**（`drawAudioStrip`）：`composePacked` 直接把条高预留进画布，
  不再"分配一张 1.1MB 的新图 + 整图拷贝"。
- 点阵编号直写像素：旧版每个点亮像素都调一次 `fillRect`，一次要做 4 次 clamp +
  2 次边界判断，画一个两位数就是 200+ 次函数调用。

**采集（`capture.js`）**

- 拼帧从 `Buffer.concat([pending, chunk])` 改成"一次 `allocUnsafe(need)` +
  按需 `copy`"。旧写法 pipe 每给 64KB 就拼一次，一帧 1.03MB 要拼 16 次，
  累计拷贝约 8.5MB/帧（12fps 下 100MB/s），全是白干。

**顺手修的**

- **文件源放完被当成异常**（`capture.js`）。`source:"file"` 播完是 `code 0`，而
  `close` 里除了 `code === null`（我们自己 kill 的）一律 reject。后果不是"多一条日志"：
  `runner` 只在 `.then()` 里写 `endedSource`，走 reject 分支那个硬闸就永远不生效 ——
  下一次 `watch` 会把同一个文件**从头再放一遍**（社区实报的"24 秒解 1955 帧、
  刷几十张图、关窗也停不干净"）。`scripts/sim.mjs` 也因此在最后一步抛异常。
- `DEFAULTS` 补上 `floorMin` / `floorMax`。三档节奏都显式传了，但直接
  `createPipeline({floorGapK: 2})` 时它们是 undefined → 兜底间隔算出 `NaN` →
  `elapsed >= NaN` 永远 false → **画面静止时兜底帧一帧都不出**。静默坏死，最难查。
- `index.js` 的 `loopLine` / `cookieWarnLine` / `listenLine` 从 `route()` 函数体内部
  提到模块顶层（原来靠函数提升才没报错，缩进还是 0）。

**删掉的死代码**

`pack.bestPlan`、`sheet.headerHeight`、`capture.ENGINES`、`speech.speechObservers`、
`chat.lastSpoken` / `__resetSpokenLog` / `__resetChatWatcher`、`pipeline.plan0`、
`stats.msDecode` / `stats.msTotal` / `pipeline.dropped`，以及 `index.js` 里两个
从未使用的 import。

### Changed — 台词追得上画面了：断句窗口砍半，台词直接标帧号

用户实报"字幕比画面落后四五秒"。那不是转写慢（130~250ms），是**断句等太久**：
原来连续说话要攒到 **6 秒**才强切，加上静音判定 0.45 秒，最坏情况下台词要等
6.5 秒才出现 —— 画面早换了。

| 参数 | 改前 | 改后 | 效果 |
|---|---|---|---|
| `max_seg`（强切） | 6.0s | **3.0s** | 最坏延迟腰斩 |
| `silence`（判定说完） | 0.45s | **0.35s** | 短句更快落盘 |
| 扫目录 | 350ms | 200ms | 平均省 75ms |

从"说完最后一个字"到"模型能读到"：**约 0.6~0.7 秒**（静音判定 350 + 扫盘 100 + 转写 150）。
从"开口"到"能读到"：最长 3.35 秒（原 6.45）。

**台词直接标帧号**：每条前面加 `#n`，表示这句最接近第 n 格画面 ——
模型不用再拿时间码自己算，一眼知道"这句配那张图"。

```
台词（…）：
  #2  15:57:32 / 9.3s  评价一个镜头的好坏，一般来说有两个维度
  #2  15:57:36 / 13.4s 第二个维度是艺术维度
```

代价：3 秒强切比 6 秒更容易把一句话切成两半（"第一个维" / "度是技术"）。
实时场景下"追上画面"比"句子完整"重要 —— 碎句模型能自己拼，晚 6 秒就救不回来了。

### Changed — 插话不再被冷却挡住

自动唤醒的 3 秒冷却是防刷屏的，套在**人的输入**上就是画蛇添足：你说完一句、
3 秒内再补一句，第二句被静默吞掉，然后以"排队消息"的形式堆在宿主里 —— 比不叫醒还糟。

现在插话**完全不受冷却限制**，只有"同一拍连发"（500ms 内刚叫醒过）才放回队列等下一拍。

### Fixed — 本地转写服务从来不会自动拉起（"看不到字幕"的真因）

2026-11-04 实报：重启后模型说"一次都没收到台词"。查下来是三个 bug 叠在一起：

1. **`asrConfig()` 把 `manage` 丢了**。它只挑了 `baseUrl / key / model / language` 四个字段，
   而"服务没起时怎么拉起"全在 `manage.start` 里 —— 于是 `ensureService()` 永远报
   `asr.json 里没写 manage.start`，服务永远不会被拉起。
2. **`httpTranscriber` 把异常吞成空串**。`catch` 里 `return ''`，上层只当"这段没人说话"：
   失败计数永远是 0、不会停、`status` 永远显示"在听、0 句"。**服务根本没起的时候，
   界面上和"视频是默片"一模一样。**
3. **失败 3 次直接 `stop()`**。而最常见的失败（服务没起 / 正在冷启动 30 秒）本来会自己好，
   停掉等于永久放弃，还会连带 kill 采集进程、把音量条一起弄没。

修完的行为：

- 开始听时先探 `GET <origin>/health`，不通就按 `manage.start` 拉起（不 await，不挡采集；
  实测 5.1 秒就绪）。**只管拉不管关** —— 服务自己有 `idleMs`。
- 转写失败改成**暂停 30 秒后重试**，文件留着不删（服务起来后接着转），目录最多留 40 段。
- `status` 的「听声音」那行会直接写 `在听但转写停了：<原因>`，不再是含糊的"在听、0 句"。

### Added — 图底下长出音轨条，台词带上本机时钟

上一版能听见了，但"听见了什么"只在文本里。这一版画到图上、把时间码写在台词旁边。

- **音轨条**（`sheet.js` 的 `addAudioStrip`）：图底下接一条 `width×0.055` 高的带子
  （高度 = 画面占行后剩下的余量，默认档 12px）。三样东西：**响度柱**（青绿，一眼看出是安静旁白还是配乐轰鸣）、
  **静音灰块**（没人说话处铺深灰，柱子压在上面 —— 早先试过"静音不画柱子"，灰块会变成
  一根根实心竖条把波形切断）、**切点刻度**（顶部黄短线，`via==='cut'` 的时刻，和宫格编号对得上）。
  配色和 `dsh-video-storyboard` 逐字节一致。
- **音量数据是白捡的**：`listen.py` 的 `LevelMeter` 复用**断句已经在算的 RMS**，每秒写一次
  `levels.json`（0.1 秒一格、留 180 秒）。不像 storyboard 要再开一次 ffmpeg 跑 `ebur128`。
  纯音乐没人说话、甚至转写服务挂了，音量条照样有。
  关键：`levels.json` **按时间格子**存，静音格子显式补 `-120dB` —— WASAPI 静音时一个字节都不推，
  照"有数据才写"出来的序列在时间轴上是断的，画成条就是"柱子之间一片黑"。
- **台词两个时间都给**：`15:57:32 / 9.3s`。本机时钟给用户回头找（实时看屏幕没有"视频进度"，
  浏览器放到第几秒我们不知道）；相对秒和每帧那个 `24.1s` 同坐标系，模型才能把话对到格。

### Changed — 画布宽度对齐 42、音轨条改成"白捡的"，每张 254 → 222 token

两刀，都不损失东西：

**① 宽度向下对齐 42**（800→798、1066→1050、1280→1260、1600→1596）。
800 会被 pad 到 812 = 19.3 格，白算一整列；798 正好 19 列，**面积只少 0.25%**。

**② 音轨条不跨行**。token 是按 42px 一行的阶梯函数：450 高的画面占 11 行、上界 462，
底下**空着 12px 也照样收 11 行的钱**。所以条高取"这段余量"（450 余 12、600 余 30、720 余 36、900 余 24），
画面一点不少、条照样有、token 一行不涨。

| 档位 | 改前 | 改后 |
|---|---|---|
| `low`（默认） | 800×494 = **254** | 798×462 = **222**（-12.6%） |
| `standard` | 1066×659 = 434 | 1050×630 = **392** |
| `high` | 1280×790 = 610 | 1260×756 = **560** |
| `ultra` | 1600×988 = 962 | 1596×924 = **860** |

对齐 + 白捡之后，**222 比加条之前的 233 还低**（因为宽度省了一列）。

副作用：`low` 档的条只有 12px（柱子最高 9px）。看得出"哪里有声音、哪里安静、切点在哪"，
但看不出精细包络 —— 这是"不跨行"的硬约束，想要粗一点的条就得占一整行（+20 token）。

`LONG_EDGE`（region 模式的单格长边）**故意不动** —— 那个尺寸是 `cellSize()` 按区域比例算的，
本来就不是 42 的倍数，改它只会连带 2/4 帧拼图，收益是个位数 token。

### 想更干净就打掉音轨条（但不省钱）

`audioStrip: false` → 798×450 = **222 token**，和带条**一模一样**（450 和 462 都在 11 行里）。

### Fixed

- `flushNow` 补的"此刻那一帧"没带 `wall` → `sheet.wallTo` 是 null，最后一张图取不到台词。

### Added

- **按"上一句说了多长"排下一次叫醒**。固定间隔（calm 30s / normal 15s / dense 8s / 逐场景 4s）
  是从**叫醒那一刻**起算的，跟上一句说了多久没关系：上一句长的时候，下一轮会在它还在说时被叫起来。
  现在默认**跟随上一句**——下一轮最早落在「上一句说完 + 0.8 秒气口」，并保留 3 秒地板防连珠炮。
  想保持旧节奏写 `"speechPacing": "guard"`（取旧间隔与"说完+气口"更晚的那个），写 `false` 完全关掉。
  用户插话不受限制。时长按文本估（中文约 5 字/秒、英文约 14 字/秒，±20% 足够），
  不需要问 TTS 引擎要音频时长。有声音适配器时以 `spoken`（开始播放）为起点；
  没有声音时以 `due` 为起点，避免文字刷屏。`status` 的循环行会显示
  `上一句约 X.Xs` 和 `下一轮最早 Ns 后`。

## [0.0.10] - 2026-11-04

### Added — 它开始听得见了：视频里的台词跟画面一起交给模型

之前只看画面：视频里的人在说什么、旁白讲到哪，模型全靠猜。
`see_now` 返回的清单里现在多一段 `台词`，时间码和每帧那个 `24.1s` 是同一个坐标系，
模型能把"这句话"和"第几格画面"对上。

链路：`examples/floating-chat/listen.py`（WASAPI loopback → 16k 单声道 → 按静音断句
→ `seg-<epochMs>.wav`）→ Node 扫目录 → 宿主 `speechToText` 或 `~/.dsh/asr.json` 的
OpenAI 兼容服务 → 台词缓冲 → `runner.attachLines()` 挂到 sheet 上。

实测（i9-12900HX / Win11）：抓回环绕 **0.3% 单核**，转写 3 秒段 **130–160ms**、
10 秒段 400ms；按静音断句，一句话说完到文字可用约 1 秒。
对比画面侧 ddagrab 0.18 核 —— 音频是零头。

**三级降级，永远不会让"看屏幕"起不来**：宿主 `speechToText`（DSH 桌面版自带
SenseVoice，社区用户零安装）→ 本地 HTTP → 都没有就只出图不出字幕，
`status` 里写明原因（`听声音：没在听 —— …`）。关掉：`DSH_SEE_AUDIO=0`。

- **"只听"模式：循环收工之后，窗口里的输入不再扔进黑洞**。以前 idle 或连续叫不醒就
  `dispose()` 整条循环，可那扇窗还摆在屏幕上 —— 用户之后打的字没有任何人读，他当然
  以为自己在跟它说话。
  现在 idle 时先看窗还在不在（`idleAction()`）：窗开着就只停采集、**留着耳朵**（`mode: 'listen'`），
  窗没了才真收工。窗口里一开口立刻回到 active 唤醒模型。
  采集**不会**自动重启 —— 模型要看图会调 `peek`，那条路才按用户原来的 region / 清晰度起管道。
  为此加了 `pausedByListen` 标志：退出只听后的第一拍会看到 `!alive`，那本来是我们自己停的，
  没有标志就会被判成 `capture-stopped`，用户刚说一句话循环就整个收工。
  `status` 里也会显示「循环：只听（…）」。
- **缺 Python 包时打印安装命令**。窗口脚本要 Pillow / mss / numpy，缺任何一个都是
  "启动后 700ms 退出、code=1"，而插件以前只把 code 原样抛出去。现在启动全失败后会跑一次
  import 探测，把缺的包名和 `python -m pip install ...` 一起报出来。

- `test/pack.test.mjs`：四条排布测试（容差、flat 判据、缓存键、部分拉伸上限）。
  这套原来缺位 —— 三个新行为改回旧代码，138 条测试一条都不红。

### Changed

- `see_now` 返回的文本多一段台词，`status` 多一行「听声音」。
- `pipeline.js` 的帧多带一个 `wall`（epoch ms），sheet 多 `wallFrom` / `wallTo` ——
  台词只有时间码没有帧号，对齐只能靠同一个时钟（`t` 是"第几秒"，掉帧就漂）。

声音适配器和 `dsh-watch-together` **共用同一个模块**（`~/.dsh/voice.json` 只写一份），
所以那边把 `examples/voice-edge-tts` 换成常驻合成器之后，这里一起变快：

| 场景 | 之前 | 现在 |
|---|---|---|
| `say` 一句（`at: null`，没有预取窗口） | 2.4~2.5 秒 | **~230ms** |

`see_now` 的事件仍然发 `at: null` 的 `due` —— 它没有时间轴，本来也预取不了。
变快不是因为提前知道台词，是常驻进程省掉了"每句重付 python 启动 + import 建连 + ffplay 启动"
这四笔固定开销。协议和 `spoken` / `skipped` 的语义都没有变。




> 社区（Win10）报的 5 条。核心是**关窗后再也回不来**，以及**出了问题只给一个 exit code**。

- 跟 storyboard 0.6.6 对齐三个排布行为：`DEFAULT_STRETCH` 0.3、flat 判据改成 `(1+τ)²`、
  逐格部分拉伸。**实时性没受影响**：240 帧全流程 30.5 → 29.1ms（帧预算 83ms/帧），
  而且排布只在判"这张该封了"的时候跑一次，不是每帧。fill 77.3% → 83.8%，箱数 -5%。
- **画布仍是 800×450，没跟着对齐 42px**：本包的 `width` 同时是采集管道的 rawvideo 尺寸
  （ffmpeg 直接按它出帧），改它要动 scale / region / PNG 三处，收益只有每张 11 token。

### Fixed

- **手动重开悬浮窗之后仍然被"挂断"拦住，只能重启 DSH**。`hangUp()` 改的是本进程内存里的一个
  布尔值，而 `bin/see-window.mjs --force` 是**另一个 node 进程** —— 它只杀/重开 python 窗口，
  碰不到那个值。用户体感就是"窗明明回来了，它还说我把窗关掉了"。
  现在 `start()` 里会判断：挂断之后 **pid 文件被重写过**（= 有人主动开过窗）就解除挂断。
  判据刻意不用 `windowAlive()` —— 残留进程同样为真，那样会把窗重新弹出来（正是以前修过的问题）。
  新增 `resumeFromReopen()` 纯判据 + 4 条回归。
- **采集提前退出时看不出原因**。以前只有 `code !== 0 且 stderr 非空` 才算失败，`code === 0`
  会静默 resolve —— 上层看起来和"正常收工"一模一样。屏幕采集**不存在自然播完**，所以现在
  code 0 和非 0 一律报错，并且带上**运行时长与已收帧数**（12fps 下 141s/1686 帧说明是跑着跑着停的，
  不是启动就崩 —— 这正是区分"缺包秒退"和"中途掉线"的关键）。
- **`capture-stopped` 之后还在连发「有新画面了」，文案里「上一句 say N 秒前」的秒数越来越大**。
  `lastSaidNote()` 用 `Date.now()` 实时算，采集停了还在造新提词，那句当然是过期的。
  现在采集死后**只允许第一拍**把已经攒好的那张报出去，之后不再产生唤醒（队列里的图仍能 `peek` 到，不丢东西）。

- **`rowOptions` 缓存键只编码了 `stretch > 0.15` 这一个布尔**，0.2 和 0.3 共用同一份候选。
  改默认容差时踩到：先算 0.2 再算 0.3，后者拿到的是没有 flat 的候选，
  `[3,4,4,4,7,7,7,2,2]` 从 1 张装下变成 2 张。改成字符串键（档位|grow|stretch|fillRows）。

### 三个踩过的坑（都有回归）

- **静音段 WASAPI loopback 一个字节都不推**（实测 3 秒静音 callback 触发 0 次）。
  所以时间码只取每块到达的墙上时间，绝不累加样本数 —— 否则静音 10 秒后一开口，
  字幕整体漂 10 秒。另外**不能用阻塞 `stream.read()`**：静音时它会一直挂着
  （实测想读 4 秒、实际卡了 19 秒），断句判据根本没机会跑。改成回调 + 队列 + `tick()`。
- **立体声必须先混单声道再降采样**。`reshape(-1, 3).mean()` 一步做完会让两个声道
  相位抵消，ASR 只认出"嗯。"。正确顺序 `reshape(-1, ch).mean(1)` → 3 点箱式平均，
  纯 numpy 就够（不用 scipy / ffmpeg）。
- **它听得见自己**。TTS 念台词 → 音箱出声 → 回环收回去 → 变成"视频里的台词"，
  然后模型接着那句话往下聊，停不下来。

  修的时候才发现：**`quiet-until.json` 只有陪看在写**（`bin/watch.mjs` 拿它防两个 SAPI 抢话），
  see-now 从来没写过 —— 也就是说 `mic.py` 的 `tts_busy()` 在 see-now 下一直是空转。
  现在在 `say` 的 `due` 事件上挂了一个**只观察、不出声**的订阅者（`voice:false`，标 true 会顶高
  `speechSubscribers()`，展示层就会一直等一个不来的 `spoken`），按字数估一个保守窗口
  （中文 4 字/秒 × 1.5 余量 + 1.2 秒收尾）。**这是"闭嘴不听"，不是"屏蔽自己"** —— 窗口内整段丢弃，
  代价是用户正好在说话、或视频里正好有人说话时，那一段也没了。

  判据还必须按**段的时间窗**、不能按"落盘那一刻"：一句话跨过窗口末尾时，落盘时已经出窗口了，
  但它的前半段仍然是 AI 的声音 —— 实测窗口只剩 0.25 秒时，整段 6 秒被当成视频台词收了进去。

### 为什么是 pyaudiowpatch

`ffmpeg -f dshow` 在这台机器上枚举不到"立体声混音"（注册表里有、设备管理器也显示启用，
dshow 就是看不到）；`soundcard` 的 loopback 两个端点、四组采样率**恒返回 0**；
`sounddevice`（PortAudio 原生）的 WASAPI host API 里**根本没有 loopback 设备**
—— 官方 PortAudio 不暴露，只有 pyaudiowpatch 那个 fork 打了补丁。它也不需要虚拟声卡。
缺这个包就静默降级，`status` 里会说缺什么。

## [0.0.9] - 2026-11-03

> 自选一块屏幕给它看（框一下就行，不用报坐标）；接社区三条反馈：
> 抓屏失败不再变透明玻璃、对话记全、语音模型可以自定义。

### Added — 自选区域（`action:"region"`）

`region:"x,y,w,h"` 是 PR #9 加的，但**谁来量这四个数**没人管：让用户去截图软件里读像素
不现实，让模型猜更不行。现在补上交互那一半：

- `see_now({action:"region"})` 起一个全屏取框窗（`pick_region.py`，和悬浮窗共用同一个
  带 tkinter 的 python），屏幕变暗 → 拖一个框 → 松手，坐标自动落盘
- 落盘在 `~/.dsh/see-now/region.json`，之后每轮 `watch` **默认就用它** ——
  模型不用记数字，用户也不用每次再说一遍
- `region:"off"` 取消，回到整屏（顺手修了撤回不生效：原来"一边有一边没有"不触发重开，
  用户点了取消画面还在抓那一小块）
- 取框前声明 per-monitor v2 DPI 感知：Tk 的坐标是逻辑像素，150% 缩放下拿去做
  `-offset_x` 会偏（和 `window.py` 同一个坑）
- 只支持主屏：虚拟桌面起点可能是负坐标，Tk 的 `+x+y` 表达不了，gdigrab 也不接受负
  offset —— 与其给一个错的矩形，不如明确说"请在主屏里框"
- **能力边界要说清**：抓的是屏幕上正在显示的像素，被别的窗口挡住就只看到挡住它的东西；
  没接 OBS，抓不到后台 / 最小化窗口（这条写进了工具描述，模型会如实转述）

### Fixed — 悬浮窗被藏起来之后没有任何办法叫回来

`hidden` 是 `~/.dsh/watch-window.json` 里的**粘性**状态，由窗口进程每 250ms 读一次。
用户点过一次「藏起来」之后，下一次 `watch` 开出来的窗**带着 `hidden:true` 启动**：
进程活着、心跳在跳、日志一行不报，但屏幕上什么都没有。工具以前完全不碰这个文件，
也没有「显示」这条 action —— 模型只能去读配置，又没有写权限，于是答
"我这边只有读权限，发不了「显示」指令"（2026-11-03 社区反馈原话）。

- 新 action `see_now({action:"window", show:true|false})`：不传 `show` 只报状态；
  改的是窗口进程轮询的那份文件，**不用重启窗口**，一拍（250ms）生效；
- `watch` / `peek` / `start` 开出一个**新**进程时自动清掉 `hidden`（`already` 时不动 ——
  那是用户自己开着的窗，可能正故意藏着）；
- `watch` 的结果、`status` 都带上 `窗口：进程 N 活着 · 心跳 0s 前 · 藏起来的（用户看不见）`；
  藏着时 `watch` 会明说「用户看不到你的 `say`」并给出那条指令。

### Fixed — 抓屏失败时窗变成一块透明玻璃

BitBlt 会在锁屏 / UAC 安全桌面 / 远程桌面 / 某些 HDR 或全屏独占的机器上失败。
以前 `grab()` 把异常直接抛给渲染线程：每帧一条 `capture error`，一帧都画不出来，
窗口只剩文字浮在桌面上 ——「背景不知道为什么变成透明的了」（2026-11-03 社区反馈）。

- 抓不到就返回一块**纯色底板**的替身截图（同尺寸复用，不每帧分配），
  模糊 / 透镜 / 圆角 / 文字全都不受影响；
- 替身同时给 `.rgb`（CPU）和 `.bgra`（GPU）：只给 rgb 的话 `DSH_GLASS_GPU=1` 的机器
  会每帧在 GPU 路径 `AttributeError`；
- 失败日志 30 秒最多一条（每帧刷屏等于没有日志）。

### Fixed — 对话现在记全了

小窗原来只有 `say` 气泡和用户自己打的字，模型正常回的话一句都不在里面，
于是它只好跟用户解释"我们的对话不会记录在窗口"。现在每轮的**正文**也会追加进
`chat.jsonl`（不朗读 —— 只有 `say` 会念），并且：窗没开着不写、`say` 已经进过窗的跳过
（避免同一句出现两遍）、超长截到 600 字。工具描述里那句"你的正文永远不会到窗里"
也改掉了，模型不会再说反话。

### Added — 语音模型可以自定义（`voice.json` 的 `options`）

核心仍然不内置任何引擎，但以前除了"用哪个适配器"没有任何透传入口，适配器只能把模型
路径写死在自己代码里 —— 用户换一个自己训的模型就得改别人的源码（2026-11-03 社区反馈）。
现在：

```json
// ~/.dsh/voice.json
{ "adapter": "D:/my-voice/index.mjs", "options": { "model": "D:/my/models/xxx" } }
```

`options` 原样交给 `attach(api, options)`，并计入挂载指纹（改了就重挂，不用重启）。
老适配器不受影响：它们本来就只接一个参数。

### Fixed — 加载失败只写进 logger，用户那一侧完全无声

`apply()` 以前把异常吞成一行 `logger.error`（只在开发者工具里）。用户看到的现象是
"这个会话里根本没有 `see_now`" —— 模型只能靠读文件猜，还把猜出来的调用当正文吐出来。
现在同一份错误追加到 `~/.dsh/see-now/plugin-error.log`（超 64KB 自动截断），
注册成功也打一行 `已注册工具 see_now（v0.0.9）`：空日志 + 有注册行 = 插件没问题，
找宿主/沙箱；有错误行 = 看堆栈。装了两份时只记一行并**整份退出**，不留两套常驻循环
各叫一次模型。

### Changed — `install-dev.mjs --check` 报版本对账

以前只说"已安装 / 已注册"，装的是哪一版要靠自己翻文件。现在直接对：

```
源码版本  : 0.0.9
副本版本  : 0.0.3  ⚠️ 和源码不一致（跑的是旧代码）
  ⚠️ 副本里 dsh.plugin.json 写的是 0.0.2 —— 和 package.json 不一致
→ 跑 `node scripts/install-dev.mjs` 同步，然后**重启 DSH Desktop**。
  （新开一个会话不够：插件树是进程启动时组合的，已加载的代码不会换。）
```

### Tests

135 条通过（新增 `region-file` 5 条、`visibility` 5 条、`picker` 1 条；
`picker` 默认 skip —— 它会真的闪一个全屏罩子，`DSH_PICK_SELFTEST=1` 才跑）。

## [0.0.8] - 2026-11-03

> 跟上上游的悬浮窗重构：窗口从一个 1931 行的单文件拆成五层。

### Changed — 同步 `dsh-watch-together` 0.2.11 的窗口

`examples/floating-chat/` 是 `scripts/sync-window.mjs` 从上游生成的产物，这次跟着更新：

- `window.py` 1931 → 1218 行，玻璃拆成 `glass_geometry`（不可变 `Geometry`）/
  `glass_capture`（抓屏 + 运动判定，CPU/GPU 共用）/ `glass_cpu` / `glass_gpu` /
  `window_widgets`；
- GPU 路径修了三个真 bug：OpenGL context 建在主线程（每帧 `cannot create texture`）、
  录屏模式没挖掉自己（永不跳帧）、`DSH_GLASS_NATIVE=1` 是假开关。
  这台机器上实测 87.9% → 32.1% 单核；
- `capturable` 模式下桌面图标被沿上下 / 左右拉成条的问题修掉了（填充只用窗口外
  四角的中位色，不再沿边缘插值）。

细节见 `dsh-watch-together` 的 CHANGELOG 0.2.11。

### Fixed — 同步脚本会漏掉拆分后的玻璃模块

`scripts/sync-window.mjs` 原来只拷 `window.py` + `mic.py` + `window_protocol.py` +
`mic-dsh.png`。上游拆包之后，只装了 see-now 的机器会直接崩在
`ModuleNotFoundError: glass_geometry` —— 而且开发机上永远复现不了（兄弟仓库里
那几个文件一直都在）。ASSETS 补上 `glass_*.py` / `window_widgets.py`。

### Fixed — 包内窗口的守卫用「单文件大小」当代理，拆包后变成假失败

`test/packaged-window.test.mjs` 原来断言 `window.py` 大于 50000 字符。拆包后它从
78KB 掉到 43KB，这条直接红。而且它本来就没守住真正的问题（漏一个模块照样发得出去）。
改成逐文件存在性 + 单文件非空 + 总量 > 90k。

## [0.0.7] - 2026-11-03

### Fixed — 心跳抖一下就被当成"用户关窗"，会话再也回不来

社区 1 例反馈"会话自己结束了"。链路是：窗口心跳 6 秒没更新（机器睡一觉醒来、
窗口主线程被拖住几秒）→ `windowAlive()` 判否 → 常驻循环**第一拍**就
`stop('window-closed')` → 落挂断说明（"用户关掉了窗……不要再调 see_now"）+ `hangUp()`
→ 之后 `watch` 一律被硬闸拦，这个会话只能重开。

根因是**一个判据回答了两个问题**：`windowAlive()` 的语义是"这窗还能不能用"
（过期就该重开），而循环要的是"用户是不是不看了"。现在分开：

- 新增 `windowPidAlive()`：只看进程在不在，不看心跳。
- 新增纯函数 `windowVerdict()`：进程没了才算 `closed`（照旧挂断）；
  进程还在、只是心跳断了算 `stalled`，连续 `WINDOW_GONE_TICKS`（3 拍 = 6 秒）才停，
  而且**不挂断** —— 下一条 `watch` 能自己把窗重开起来。
- 停因照旧能从 `see_now({action:"status"})` 的 `循环：已停（…）` 看到，
  现在多了 `window-stalled` 这个值，正好用来区分"用户关的"和"它自己卡了"。

回归：`test/heartbeat.test.mjs`。

## [0.0.6] - 2026-11-02

> 主题：**macOS 能用**（avfoundation 移植），外加 issue #1 / #2 / #3 一起收掉。
> macOS 与声音适配器那两块来自 **布丁** 的补丁（`macos-port.patch`，13 文件 / +735−35）。

### Added — `avfoundation` 屏幕/摄像头源

- 屏幕：`-f avfoundation -framerate 12 -pixel_format nv12 -capture_cursor 0 -i "Capture screen 0:none"`。
  音频写 `none`，否则某些系统会去开麦克风、多弹一次权限。
- 摄像头 / OBS 虚拟摄像头：同样走 avfoundation，`-i "<设备名或索引>:none"`。
- 局部裁剪：avfoundation 没有 gdigrab 的 `-video_size`，改在滤镜里 `crop`（坐标按采集分辨率算）。
- `pickScreenEngine()` 按平台分派：macOS 探 avfoundation、Windows 探 ddagrab、其它平台**明确报错**，
  不再假装能用。

### Added — 像素格式探针

屏幕输入**不支持** ffmpeg 默认的 `yuv420p`，每个进程都会刷一行 "not supported" 到 stderr
（真出错时被截断的 300 字里全是它）。现在探针按 CPU 从省到费试
`nv12` → `uyvy422` → `bgr0` → 设备默认，挑第一个真能出帧的并缓存。

### Added — `binaries.js`：自己找 ffmpeg

DSH 桌面版把 ffmpeg 放在 `~/.dsh/tools/ffmpeg/bin`，**不进 PATH**。原来写死裸 `'ffmpeg'`，
在 macOS 上就是 ENOENT，而且看起来像"插件坏了"。现在按
`DSH_FFMPEG_PATH` → `FFMPEG_PATH` → `DSH_FFMPEG_DIR` → `$DSH_HOME/tools/ffmpeg/bin` → `$DSH_HOME/bin` → PATH 找。

### Added — 屏幕录制权限提示

macOS 没给「屏幕录制」权限时 ffmpeg **不报错**：exit 0、帧数正常、画面全黑。
探针算平均像素，全黑就在 `start` 的返回里带一句去系统设置的提示。

### Fixed — 每次 `stop` 都往 `lastError` 里写一条假错误

`stop()` 是 SIGKILL，子进程 `code` 是 `null`。原来的判断 `err.trim() && code !== 0`
把"我们主动杀的"也算成失败 —— 只要 stderr 有过任何一行输出（macOS 上就有），
每次收工都会盖一条 `ffmpeg exit null`。现在 `code === null` 一律按正常收尾处理。

### Fixed — 测试改成了平台无关

原来的采集参数断言全是 Windows 引擎行为，在 Mac 上跑会走 avfoundation 分支。
现在显式传 `platform`，并补了 macOS 屏幕/摄像头/裁剪三条和"其它平台明确报错"一条。
#### Added — 声音适配器（macOS / `say`）

`examples/voice-say-mac.mjs`：把「该念了」翻译成一次 `say`，音色语速读 `~/.dsh/tts.json`
（和 `dsh-watch-together` 共用）。核心仍然不内置引擎，只认 `~/.dsh/voice.json` 里的
`adapter` 路径。

三条实现上的决定：**不排队**（正在念时新句子直接 `skipped` —— 等它念完，画面早就过去了）、
**`spoken` 在进程起来那一刻发**（展示层"字跟着声音走"）、**detach 要杀进程**
（关窗时正在念的那句必须立刻停）。

#### Added — `ensureConfiguredVoice()`：每次调用前检查一次

原来只在插件启动时读一次 `~/.dsh/voice.json`，于是「配置文件是插件启动之后才写的」这种情况
必须重启整个 DSH。现在工具入口每次都过一遍：

- 没配 → 什么都不做；
- 配了指纹没变 → 一次读文件的代价就返回；
- 指纹变了（换了适配器，或改了 `tts.json` 内容）→ 卸载重挂。

指纹用 `tts.json` 的**内容摘要**而不是 mtime：mtime 只到毫秒，同一毫秒内两次等长写入会被判成
"没变"—— 写这个的单测里当场踩到，改成 sha256 前 16 位。代价是这个几十字节的文件每轮读一次。


### Fixed — 持续陪看链路（#1）

- **`peek` 不再丢弃已拼好的图**：它原来走 `flushNow()`（插话专用），会把 `sheets` 清空、
  再把"此刻那一帧"塞成一张新图 —— 后台喊"有新画面了"、模型调 peek，拿到的是当场截的一张，
  攒好的多帧摘要反而没了（复现：`queued [0,2,4]` → `[5.92]`、`pending 0`）。现在走 `take()`，
  取一张少一张；队列空就返回 `null`，不再凭空造图。
- **循环 owner 在 watch 开始前锁定**：`watch` 阻塞 15~40 秒，期间任何会话的 `session/event`
  都会改写 `lastSessionId`；循环是等它返回才建的，现取就会绑到"等待期间最后说话的那个会话"
  （复现：A 发起 watch，结束后 `loop.session === B`）。
- **`minFrames` 在正常返回路径也生效**：以前只有超时分支检查，队列先到的路会交一张 1 帧的图
  还报 `ok: true`。现在不够就丢掉接着等。顺带理清"逐帧模式 × minFrames"：逐帧一张图只有 1 帧，
  `minFrames > 1` 永远等不满，会让路并说明。

### Fixed — 悬浮窗可用性（#2）

- **关窗后能自己重开**：新增 `bin/see-window.mjs`（`npx dsh-see-window`，支持 `--status` /
  `--force` / `--close`）。原来只有模型调 `watch` 才能拉起来，点了 × 就只能重启 DSH。
- **高 DPI 下窗口不再变小**：进程声明了 per-monitor v2 DPI 感知，Tk 坐标因此全是物理像素 ——
  150% 屏上摆 760×560 观感只有 506×373。现在默认尺寸按 `GetDpiForSystem()/96` 放大，
  字号同步走 `tk scaling`。用户已有的 `geometry` 配置仍然优先，不会被强行改大。
- **spawn 失败不再"假成功"**：窗口每秒写一个心跳文件，`windowAlive()` 除了 pid 还会看它 ——
  pid 被复用、进程活着但界面卡死、或是一张全透明的空窗，都会判死，于是下次能重开。
  `--force` 现在真的会先收掉旧进程（原来会叠两个窗）。没有心跳文件的旧窗口不误杀。

### Changed — 安装方式规范化（#3）

README 的主路径改成 `dsh plugin --profile web add dsh-see-now`（DSH 自带的 profile 级 pnpm
包装器，装前预检 engines/peer、装后自动登记 `dsh.bundle`），`install-dev.mjs` 收进
"从源码装（改代码时用）"折叠块。

## [0.0.5] - 2026-11-02

`examples/floating-chat/window.py` 同步上游 `dsh-watch-together` **0.2.4**（生成产物，
`npm run sync:window` 自动更新）。0.0.4 带出去的那份窗口有两个问题，这个版本一起修掉：

### Fixed — 气泡里的字一直黑白闪

字色是按背景亮度选的（气泡透明，背后就是桌面/视频）。原来每 0.12 秒按
`p50 < 0.50` 硬切白/深两色，画面一动亮度就在阈值附近来回穿，字一秒能翻七八次。
现在改成**滞回**（白的暗到 0.38 才翻深、深的亮到 0.62 才翻白）+ **连续两次同向才切**，
同样 16 次抖动从翻 15 次降到 0 次。顶部细条同样处理。

### Changed — 玻璃合成与气泡布局（上游 PR #28）

- 小框（气泡/输入框）边缘改用 blur 1.45 的帧做 smoothstep 过渡，不再二值硬切。
- CPU 管线补齐外缘 R/B 色散与上一帧运动混合（原来只有 GPU 有）；移动帧跳过色散，
  拖动/滚动响应更快。
- 消息气泡改成按正文实测的自适应宽高，时间戳移到气泡上方不再占框内空间。
- 麦克风回到玻璃帧合成（`MIC_POS`），不再在 Canvas 上单独建图。

## [0.0.4] - 2026-11-02

> 主题两件：**协议换成 Apache-2.0**，以及**常驻循环学会自己收工**。

### License — 改成 Apache-2.0

- `PolyForm-Noncommercial-1.0.0` → **`Apache-2.0`**。个人、公司内部、闭源产品、SaaS、
  二次分发都不需要授权、不收费，保留 `LICENSE` 与 `NOTICE` 即可。
- **删掉 `CLA.md` 与 `COMMERCIAL.md`**：Apache-2.0 下不需要贡献者签 CLA，
  也没有"商业授权"这回事了。`package.json` 的 `files` 同步移除这两个文件。
- `NOTICE` 重写：标准 Apache 声明 + 保留原来那份"这个项目**不做什么**"（不上传屏幕、
  不连续录制、不内置采集驱动、不内置 TTS 引擎）。
- `README` 的「授权说明」与「协议」两节、`CONTRIBUTING.md` 第一节、PR 模板里的 CLA 勾选项
  全部同步；`examples/floating-chat/` 不再需要"单独 Apache"的例外说明 —— 整个包同一个协议。
- README 挂上**赞赏码**（`docs/images/reward-qr.png`）：纯自愿，**不解锁任何功能**，
  也不影响以后的授权方式。

### Fixed — 常驻循环不再"卡读图循环"

社区实报：装上之后会话会一轮一轮读图，用户什么都没问也不停。根因是常驻循环
**只有"采集停了"一个退出条件** —— 屏幕一直在动（放视频、刷网页）就会每 `wakeMinGapSec`
叫醒模型一次、模型看一眼图回一句、下一张再叫一次，永远不停，而且每次都是一轮模型调用。

- 新增 `shouldGoIdle()`，两条收工线互为兜底：
  - `IDLE_STOP_MS`（3 分钟）：**没开悬浮窗**且用户超过 3 分钟没说话 → 停。
    悬浮窗开着就不按这条判 —— 那是陪看场景，两小时的电影中途不说话是正常的。
  - `MAX_AUTONOMOUS_WAKES`（8 次）：连续自动唤醒都没人搭理 → 停，窗开着也算
    （防"窗开着但人走了"）。
  - 用户一说话，计数与时间戳都重置。
- 收工不是"突然哑掉"：会在窗口里留一行灰字（`（有一阵没人说话了，我先停一停；要看再说一声。）`），
  且不朗读。
- `test/idle.test.mjs` 三条用例钉住：上限到就停、没窗+久不说话就停、窗开着不按时间判。

### Changed — 悬浮窗同步到 `dsh-watch-together` 0.2.3

`examples/floating-chat/window.py` 是**生成产物**（`npm run sync:window` / `prepack` 自动同步），
这次带上游 0.2.3 的一整轮窗口修复：

- 气泡改成「时间头 + 两行正文」，88px 统一高度，超长按框高折行/截断，标点不落行首。
- 折叠不再重建整窗几何（原来会在 `rounded_mask` 抛 `y1 must be >= y0`）；折叠不跳回原位、
  折叠背景有圆角、配置存展开高度。
- 每 1.8 秒重新置顶一次，DSH 抢焦点后浮窗不再被压下去。
- 拖动/缩放越界钳位，抓屏前挡掉非正尺寸（`Region has zero or negative size` 每帧刷日志、
  背景永久花不了）。
- snapshot 模式不再被 `_tick` 重新打开 WDA；`window` 接口 hide/show 兼容只返回布尔的实现。
- 麦克风改 Canvas 矢量图标，不再往合成帧上贴第二层。

### Fixed — 版本号漂移

`dsh.plugin.json` 还写着 `0.0.2`，与 `package.json` 的 `0.0.3` 不一致。这次一起对齐到 `0.0.4`
（宿主按 `dsh.plugin.json` 认版本，漂着会让"装了新版但页面显示旧版"）。

## [0.0.3] - 2026-11-01

首个公开版本：让 AI 实时看见屏幕 —— 按画面变化量筛帧、拼成一张图推进会话。
