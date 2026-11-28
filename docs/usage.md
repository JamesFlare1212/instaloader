# 使用

在 checkout 根目录运行。把示例中的用户名换成你有权访问的账号：

```sh
python run.py --login YOUR_USERNAME --dirname-pattern .download/{target} --reels PROFILE
python run.py --help
```

- 默认无头运行；设置 `INSTALOADER_CAMOUFOX_HEADED=1` 可显示窗口。`--headless` 可对单次运行强制无头。
- 登录和浏览都启用 Camoufox 的鼠标轨迹拟人化。用户名逐键输入，密码和验证码直接填入已检查的输入框。
- 列表按视口或面板高度滚动。同一会话读完内容页后，下一次内容导航至少间隔 2 至 6 秒，最常见约 3 秒。下载、写文件和其他操作耗时计入间隔；首个内容页、登录、会话检查和页内操作不额外等待。`--no-sleep` 可关闭换页间隔，不关闭限流或访问受限时的停止逻辑。
- 登录后会保存会话；如需指定位置，用 `--sessionfile`。不要分享会话文件。要使用 `--load-cookies`，先执行 `python run.py --python -m pip install -e ".[browser_cookie3]"`。
- 页面没展示的帖子、评论或社交列表可能缺失；滚动到底不代表遍历了全部历史。访问受限时不会切换到匿名身份重试。打开 Stories 可能标记为已读；不拼接分段视频。
- 旧用户名无法确认或已属于其他 ID 时，需要先有保存的数字 ID。工具用当前会话已见的新用户名，或归档目录顶层最多三条作者 ID 匹配的帖子链接寻找账号，再核对当前主页的 ID。只有 ID 没有可用线索时，无法反查用户名；不会据此认定账号已删除或改名。
- 确认改名后，`--dirname-pattern ".download/{target}"` 会把旧目录改成新用户名；固定共用目录只改 `<用户名>_id` 文件。使用 `--latest-stamps` 时只改 stamps 记录，不移动目录。目标已存在时不覆盖。
- 原有媒体命名和 JSON/XZ 归档可继续使用。续传记录改为页面链接，不要沿用上游 API 游标。
- Python API 仍使用 `from instaloader import Instaloader`。用 `python run.py --python your_script.py` 运行，使用 `with Instaloader() as loader:` 关闭浏览器。
