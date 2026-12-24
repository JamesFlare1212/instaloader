# 命令行参数参考

在仓库根目录运行 `python run.py [选项] [目标 ...]`。首次使用先执行 `python run.py --setup`。默认下载目标主页的头像和可见帖子，按目标分目录保存；不指定目标时，仍可单独登录或导入会话。页面没有展示的内容不保证能下载，详见[使用与限制](usage.md)。

## 启动器与帮助

| 参数 | 用法 |
| --- | --- |
| `--setup` | 单独运行 `python run.py --setup`：创建或复用 `.venv/`，安装本仓库及依赖，并安装 Camoucat。不能与下载选项组合。 |
| `--python` | 仅用作第一个参数；将后续参数交给 `.venv/` 的 Python，而不是下载器。例如 `python run.py --python -m pip list`。 |
| `-h`、`--help` | 显示下载器的常用参数和本机默认路径后退出。本文也列出了帮助中隐藏的兼容选项。 |
| `--version` | 输出当前下载器版本后退出。 |

## 目标怎么写

| 目标 | 下载内容与条件 |
| --- | --- |
| `PROFILE` | 指定用户的主页；不要加 `@`。多个用户名用空格分隔。私密主页需要登录且已有查看权限。 |
| `"@PROFILE"` | 展开该用户**关注的人**，再按主页选项下载这些账号；不是下载其粉丝。需登录。 |
| `"#hashtag"` | 下载话题页可见的帖子及话题头像。此 fork 需要登录；加引号避免 `#` 被 shell 当成注释。 |
| `"%LOCATION_ID"` | 下载地点页的帖子。`%` 后接数字 ID；需登录。 |
| `:feed` | 当前登录账号的动态流。 |
| `:stories` | 当前登录账号所关注用户的 Story；与 `--stories PROFILE` 指定单个主页不同。 |
| `:saved` | 当前登录账号收藏的帖子。 |
| `-- -SHORTCODE` | 下载单条帖子。取帖子链接 `/p/SHORTCODE/` 中的短码，前置一个 `-`；把选项放在 `--` 前，避免短码被解析成选项。 |
| `filename.json`、`filename.json.xz` | 从已有 Post 或 StoryItem 元数据重新下载，以元数据所在目录作为目标；不接受 Profile JSON。媒体下载仍可能需要联网和登录。 |
| `+args.txt` | 从文本文件读取目标和选项，每行一个参数，不写 shell 引号。例如依次写三行：`--login`、`YOUR_USERNAME`、`nasa`。 |

## 关注列表与扫描任务

| 参数 | 用法 |
| --- | --- |
| `--list-following [PROFILE]` | 打印指定账号关注的人；省略 `PROFILE` 时打印当前登录账号关注的人。 |
| `--list-followers [PROFILE]` | 打印指定账号的粉丝；省略 `PROFILE` 时打印当前登录账号的粉丝。 |
| `--config FILE` | 从 TOML 配置运行[扫描任务](usage.md#配置扫描任务)。任务指定登录账号、目标和栏目，不与命令行的目标、登录来源或栏目开关混用。 |
| `--task NAME [NAME ...]` | 按给定顺序运行一个或多个 `[tasks.NAME]`；只有一个配置任务时可省略。 |

两种列表命令都需要 `--login` 或 `--load-cookies`，只输出 `id`、`username`、`nickname` 三列。不下载内容；不能同时使用两种列表命令，也不能与下载目标或 `--config` 混用。

## 主页下载范围

| 参数 | 对默认行为的改变 |
| --- | --- |
| `--no-posts` | 跳过普通帖子；仍可下载头像和显式启用的其他内容。也可用于话题目标。 |
| `--no-profile-pic` | 不下载主页或话题头像。 |
| `-s`、`--stories` | 附加下载指定主页当前可见的 Story。需登录；打开查看器可能标记为已读。 |
| `--highlights` | 附加下载主页的精选 Story 和封面。需登录。 |
| `--tagged` | 附加下载标记了目标用户的帖子。 |
| `--reels` | 附加下载主页 Reels 栏目。 |
| `--igtv` | 附加下载页面可见的 IGTV 条目。 |
| `-P`、`--profile-pic-only` | 兼容选项：保留头像、跳过普通帖子；不取消显式启用的其他栏目。仅下载头像也可写 `--no-posts PROFILE`。 |
| `--stories-only` | 兼容选项：启用 Story 并跳过普通帖子，但不会自动跳过头像。只需要 Story 时用 `--stories --no-posts --no-profile-pic PROFILE` 并登录。 |

## 媒体和元数据

| 参数 | 用法 |
| --- | --- |
| `--slide 选择器` | 只取轮播帖的指定项，默认全部。序号从 1 起；`2` 取第 2 项，`2-4` 包含两端，`last` 取末项，`3-last` 从第 3 项到末项。 |
| `--no-pictures` | 跳过帖子的图片及视频缩略图，但保留视频。不是跳过主页头像的开关。 |
| `-V`、`--no-videos` | 跳过视频文件，不自动关闭缩略图。 |
| `--no-video-thumbnails` | 不另存视频缩略图；不影响帖子里的普通图片。 |
| `-G`、`--geotags` | 登录后，若帖子提供位置，另存含地点名和地图链接的文本；可能需要额外请求。 |
| `-C`、`--comments` | 登录后下载或更新帖子的评论 JSON；增加页面读取，不保证包含未展开的回复。 |
| `--no-captions` | 不写帖子或 Story 的说明文本；不影响 JSON、位置文件。不能与下面的文本模板合用。 |
| `--post-metadata-txt 模板` | 指定帖子 `.txt` 内容，默认 `{caption}`。可重复传入，每个模板占一行，如 `--post-metadata-txt "{shortcode}" --post-metadata-txt "{caption}"`。 |
| `--storyitem-metadata-txt 模板` | 指定 StoryItem 的 `.txt` 内容，默认不写；同样可重复，例如 `--storyitem-metadata-txt "{date_utc}"`。 |
| `--no-metadata-json` | 不保存描述下载对象的元数据 JSON；不会关闭独立的评论文件。 |
| `--no-compress-json` | 将元数据保存为易读的 `.json`，而不是默认的 `.json.xz`。不重新启用已关闭的元数据。 |
| `--metadata-json` | 兼容旧命令。元数据默认已启用，此参数不改变行为，也不能覆盖 `--no-metadata-json`。 |

## 数量、筛选和增量更新

帖子和 Story 的筛选器会执行 Python 表达式，不是沙箱；只运行可信的表达式。

| 参数 | 用法 |
| --- | --- |
| `-c N`、`--count N` | 对每个话题、地点、`:feed` 或 `:saved` 最多尝试前 N 条帖子。按筛选前的序号计，不保证得到 N 个文件；不限制普通主页。 |
| `--post-filter 表达式`、`--only-if 表达式` | 下载列表中使 Python 表达式为真的帖子；变量名对应 `Post` 属性。例如 `--post-filter "is_video and date_utc >= datetime(2025, 1, 1)"`。也适用于 Post JSON 目标，但直接指定短码不会筛选。 |
| `--storyitem-filter 表达式` | 按 `StoryItem` 属性筛选 Story 或精选中的条目，例如 `--storyitem-filter "is_video"`。 |
| `-F`、`--fast-update` | 按 shortcode 跳过本地已归档的整帖，继续扫描后续帖子，不检查帖内缺项。不加此选项时按文件补缺；所有模式都跳过已有媒体文件。 |
| `--latest-stamps [文件]` | 按主页保存最近下载时间，用于下次增量更新，即使媒体目录已移走。省略文件名时使用配置目录的 `latest-stamps.ini`。为免把用户名当文件名，写 `python run.py nasa --latest-stamps` 或 `python run.py --latest-stamps=.download/stamps.ini nasa`。 |

## 登录与会话

| 参数 | 用法 |
| --- | --- |
| `-l 用户名`、`--login 用户名` | 用自己的账号登录，与下载目标用户名无关。优先复用已保存的会话；没有有效会话时交互登录。与 `--load-cookies` 互斥。 |
| `-p 密码`、`--password 密码` | 为 `--login` 提供密码。推荐省略并按提示输入，避免密码出现在 shell 历史、进程列表或参数文件中。 |
| `-f 路径`、`--sessionfile 路径` | 指定会话读写文件，默认是配置目录的 `session-用户名`。保存的是登录凭据而非密码，请勿分享。 |
| `-b 浏览器`、`--load-cookies 浏览器` | 从已登录 Instagram 的浏览器导入 Cookie，验证后保存为会话，下次可用 `--login 用户名`。先安装 `python run.py --python -m pip install -e ".[browser_cookie3]"`。浏览器名可用 `brave`、`chrome`、`chromium`、`edge`、`firefox`、`librewolf`、`opera`、`opera_gx`、`safari`、`vivaldi`。 |
| `-B 文件`、`--cookiefile 文件` | 与 `--load-cookies` 搭配，指定源浏览器配置中的 Cookie 数据库，省略时由浏览器导入库查找。它不是 `--sessionfile`。 |

默认配置目录：Windows 通常为 `%LOCALAPPDATA%\Instaloader`；macOS / Linux 为 `$XDG_CONFIG_HOME/instaloader`，未设置时为 `~/.config/instaloader`。

## 归档路径与续传

| 参数 | 用法 |
| --- | --- |
| `--dirname-pattern 模板` | 输出目录，默认 `{target}`。例如 `--dirname-pattern ".download/{target}"` 按输入目标归档；帖子模板中的 `{profile}` 表示作者，对动态流等目标两者可能不同。 |
| `--filename-pattern 模板` | 帖子和 Story 在上述目录中的文件名前缀，默认 `{date_utc}_UTC`；例如帖子可用 `"{date_utc}_UTC_{shortcode}"`。使用相应对象具备的字段，不必附加扩展名。 |
| `--title-pattern 模板` | 主页头像、话题头像和精选封面的文件名前缀。目录模板含 `{target}` 或 `{profile}` 时默认 `{date_utc}_UTC_{typename}`；否则默认 `{target}_{date_utc}_UTC_{typename}`，以区分同目录的目标。 |
| `--sanitize-paths` | 生成同时适用于 Windows 和 Unix 的文件和目录名，适合跨系统复制归档。 |
| `--resume-prefix 前缀` | 指定迭代续传文件名前缀，默认 `iterator`。下次使用同一路径和前缀读取中断位置；用于列表进度，不是媒体文件的断点续传。 |
| `--no-resume` | 不读旧续传文件，也不在中断时保存新进度。不能与 `--resume-prefix` 合用。 |
| `--use-aged-resume-files` | 隐藏选项：允许读取超过有效期的续传记录；不保证旧记录仍有效，也不能转换上游 API 游标。 |

## 浏览器、连接与日志

| 参数 | 用法 |
| --- | --- |
| `--headless true`、`--headless false` | `true` 隐藏浏览器窗口，`false` 显示窗口。显式指定时优先于环境变量；省略整个选项时默认无头，除非设置了 `INSTALOADER_CAMOUCAT_HEADED=1`。 |
| `--user-agent 字符串` | 指定浏览器 User-Agent；默认使用 Camoucat 自身的值。 |
| `-S`、`--no-sleep` | 关闭常规换页间隔和媒体连接错误重试前的等待；不关闭 429 冷却。 |
| `--max-connection-attempts N` | 媒体传输发生可重试的连接错误时，最多尝试 N 次（含首次），默认 `3`；设为 `1` 不重试。请用正整数，本 fork 的媒体重试不支持用 `0` 无限重试。 |
| `--request-timeout 秒` | 单次请求超时，默认 `300` 秒，可用小数。每批帖子列表也受此时限约束（设为 `0` 时列表仍限 `300` 秒）；超时会重建下载浏览器，不把未读完的列表算作完成。不是整个任务的时限。 |
| `--abort-on 状态码列表` | 收到列出的 HTTP 状态时直接中止而非重试；多个 100–599 范围内的状态码用逗号连接，例如 `--abort-on 500,503`。不替换后端已有的访问保护。 |
| `--retry-429`、`--no-retry-429` | 临时 HTTP 429 时冷却后重试当前读取或媒体下载。冷却依次至少 5、10、20、40、60 分钟，遵守更长的 `Retry-After`。默认启用，可用 `--no-retry-429` 关闭。不会重试登录表单或覆盖 `--abort-on 429`。 |
| `--request-log FILE` | 写入新建的 JSONL 文件，记录请求起始时间、状态码、`Retry-After` 和冷却。不记录 Cookie、查询参数或请求体。 |
| `-q`、`--quiet` | 抑制常规下载日志，保留错误；无人值守任务应预先准备有效会话，避免需要交互验证。 |
| `--no-iphone` | 兼容选项；本 fork 不使用移动 API，省略也不会启用它。 |
| `--commit-mode` | 隐藏的旧参数；解析器接受，但不改变下载或写盘行为。 |
