# 使用

遇到浏览器页面访问限制而中止下载时，终端会显示诊断目录。当前工作目录的 `.instaloader-diagnostics/` 为每次中止单独保存 `abort.json`（UTC 时间、目标路径、实际页面和中止原因）和 `page.png`（当时的可见页面）。登录或校验 session 时报 `Account request restricted or unsafe redirect` 也会写入同一目录；`abort.json` 的 `event` 记录第一个触发保护的请求及原因，便于区分 HTTP 错误、请求失败和不安全跳转。日志中的网址不含查询参数和片段；截图可能包含账号或私密内容，请先脱敏再分享。不再需要时可删除诊断目录。

所有目标写法、参数别名、默认值和组合限制见[命令行参数参考](cli.md)。

在 checkout 根目录运行。把示例中的用户名换成你有权访问的账号：

```sh
python run.py --login YOUR_USERNAME --dirname-pattern .download/{target} --reels PROFILE
python run.py --help
```

- 默认无头运行；设置 `INSTALOADER_CAMOUCAT_HEADED=1` 可显示窗口。未设置时兼容旧变量 `INSTALOADER_CAMOUFOX_HEADED`。单次运行可用 `--headless true` 隐藏窗口，或用 `--headless false` 显示窗口；命令行优先于环境变量。
- 登录时，程序只在已检查的表单中填写凭据。若 Instagram 打开网页验证码页面，请用 `--headless false`，并在同一浏览器窗口完成验证；核对登录账号后才会继续。
- 列表按视口或面板高度滚动。同一会话读完内容页后，下一次内容导航至少间隔 2 至 6 秒，最常见约 3 秒。下载、写文件和其他操作耗时计入间隔；首个内容页、登录、会话检查和页内操作不额外等待。`--no-sleep` 可关闭换页间隔，但不跳过 `--retry-429` 的冷却。
- 遇到临时 HTTP 429 时，默认按 5、10、20、40、60 分钟递增冷却；如果 `Retry-After` 更长则按服务器要求等待。只重试当前读取或下载，不重发密码或验证码；最多重试五次。可用 `--no-retry-429` 关闭。登录验证、明确拒绝访问和 `--abort-on 429` 不走这条重试路径。
- `--request-log FILE` 记录浏览器请求、响应、失败和冷却事件。用同一来源的请求记录统计限流前的滑动窗口；不能把观察到的请求量当作 Instagram 公布的配额。日志不保存查询参数、Cookie 或请求体，但仍可能包含账号和页面路径。
- 登录后会保存会话；如需指定位置，用 `--sessionfile`。不要分享会话文件。要使用 `--load-cookies`，先执行 `python run.py --python -m pip install -e ".[browser_cookie3]"`。
- `@账号` 从主页点击关注数读取弹窗，不直接导航到关注列表 URL。只使用弹窗行里的账号；能匹配唯一 ID 时不为查询 ID 单独打开每个主页。
- 帖子列表优先复用主页首屏，翻页保留列表的滚动位置；续传或列表页被替换时才按已见短码恢复。重建已中断的长列表时允许滚得更深；未到达已存位置时不把回放当作完成。滚动到底不代表历史完整。只下载媒体时可以复用已经校验完整的网格数据；完整 JSON、额外字段或不完整的轮播和视频仍读取详情页。
- 主页没有可见 Reels 标签时正常跳过。直接打开 Reels 后若回到同一主页且确认没有该标签，也按当前账号无可见 Reels 处理；登录失效、访问受限或页面无法辨认不算空列表。
- 合作 Reel 若从当前账号列表跳到同一短码的原作者页面，只要帖子列出了当前账号（已接受或受邀的协作者），就归档到当前目标目录，元数据保留原作者。使用 `{target}` 分目录时，不跨账号去重。轮播缺片或只有占位图时不按完整帖保存。
- 所有模式都跳过已有媒体文件。`--fast-update` 在当前输出目录按 shortcode 跳过整帖，不检查轮播、视频或其他附件是否齐全，仍继续翻页。要补缺，请去掉 `--fast-update`。工具从帖子 JSON/XZ 或关闭 JSON 时写入的 `.post-id` 识别帖子；无法确认 shortcode 的旧媒体按文件处理。`--latest-stamps` 和适用目标的 `--count` 可以限制扫描范围。集合中有下载错误时不推进该次时间戳。
- Posts 和 Tagged 分开判空：没有链接时，只有对应栏目的零计数或页面明确的空提示才算空；如果计数为正或缺少依据，会报告 `Incomplete grid`。普通 Story 查看器跳回首页或主页时，优先使用已收到的目标集合，否则核对同一账号的动态状态。`Incomplete story scan` 表示本次未读到集合，应重查；不表示账号没有动态。
- 普通限时动态（`--stories` 和 `:stories`）默认保存到 `账号/：stories/`，精选动态仍保存在各自的精选目录。
- `--stories` 遇到无法确认的 Story 会报告该账号并继续；打开查看器可能标记为已读。遇到登录验证或明确拒绝访问时停止，不切换到匿名身份。已知私密且未获查看权限的主页会报告权限错误，而不是当作空列表。
- `--comments` 保存页面已提供且能对应到主评论的回复，不保证抓全未展开的对话。IGTV 总数未知时仍可下载可见条目。分段视频不拼接。
- 旧用户名无法确认或已属于其他 ID 时，需要先有保存的数字 ID。工具先验证当前会话已见的新用户名；否则从归档目录顶层按文件名排序的两端交替选帖，只检查作者 ID 匹配的帖子，每个账号每次恢复最多检查 10 条不同的旧帖。核实当前主页 ID 后立即停止；遇到身份冲突或验证会停止，不覆盖归档。只有 ID 没有可用线索时，无法反查用户名；不会据此认定账号已删除或改名。
- 确认改名后，`--dirname-pattern ".download/{target}"` 会把旧目录改成新用户名；固定共用目录只改 `<用户名>_id` 文件。使用 `--latest-stamps` 时只改 stamps 记录，不移动目录。目标已存在时不覆盖。
- 原有媒体命名和 JSON/XZ 归档可继续使用。续传记录改为页面链接，不要沿用上游 API 游标。
- Python API 仍使用 `from instaloader import Instaloader`。用 `python run.py --python your_script.py` 运行，使用 `with Instaloader() as loader:` 关闭浏览器。

## 打印关注与粉丝列表

```sh
python run.py --login YOUR_USERNAME --list-following
python run.py --login YOUR_USERNAME --list-following PROFILE > following.tsv
python run.py --login YOUR_USERNAME --list-followers PROFILE > followers.tsv
```

省略 `PROFILE` 时查询当前登录账号。程序打开目标主页，再点击 Following 或 Followers 计数器，只读取当前会话有权看到的弹窗内容；导出的行数不保证和主页计数相同。遇到访问限制或无法确认空列表时会报错。重定向时输出 UTF-8 TSV；日志和错误仍在终端显示。优先从弹窗数据读取 ID 和昵称，必要时打开对应主页；取不到昵称时留空。

## 配置扫描任务

把 [scan.example.toml](../scan.example.toml) 复制为 `scan.toml`，修改后运行：

```sh
python run.py --config scan.toml --task following
python run.py --config scan.toml --task following selected
```

每个 `[tasks.任务名]` 单独配置。只有一项任务时可以省略 `--task`。指定多个任务时，程序先校验选中的任务，再按命令行顺序逐个运行，各自使用配置的登录账号和会话文件。不同登录账号不能共用命令行传入的 `--sessionfile` 或 `--password`。

单项任务出现非致命错误时，后续任务仍会运行，最终返回非零状态。遇到登录失败、下载中止或用户中断时不再启动后续任务。

| 字段 | 用法 |
| --- | --- |
| `login` | 登录账号的用户名（不加 `@`）。复用已有会话，不在配置中写密码。 |
| `sections` | 只扫描列出的栏目，可选 `posts`（帖子）、`reels`、`stories`（快拍）、`highlights`（精选）、`tagged`（被标记）、`igtv`、`profile-pic`（头像）。至少选一项。 |
| `following` | 设为 `true` 时从登录账号的关注列表取目标；默认 `false`，只扫描 `include` 中的账号。 |
| `exclude_ids` | 从关注列表排除的数字 ID 或带引号的组名，例如 `["officals", "stars", 123456789]`。只在 `following = true` 时使用。 |
| `include` | 按用户名额外加入账号，例如 `["nasa", "natgeo"]`，不加 `@`。显式加入的账号不受 `exclude_ids` 影响，重复账号只下载一次。 |
| `sessionfile`、`dirname_pattern` | 可选，会话路径和下载目录模板；相对路径以当前工作目录为准。命令行的 `--sessionfile`、`--dirname-pattern` 优先。 |

在第一个 `[tasks.*]` 前定义 ID 组，例如 `officals = [20311520, 45374573700]`。组内只填正整数 ID；多个任务可引用同一组，引用时给组名加引号。排除时合并各组和直接填写的 ID，重复 ID 只算一次。

可附加 `--fast-update`、`--latest-stamps` 等扫描选项。`scan.toml` 已被 Git 忽略。
