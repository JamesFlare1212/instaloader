# Instaloader · Camoucat fork

这个 fork 用 Playwright 驱动 Camoucat Firefox，读取 Instagram 页面实际展示的数据，不直接重放上游的私有 API。它保留 Instaloader 的归档格式，但不保证能遍历账号的全部历史内容。

**仅支持 Python 3.13 及以上，从本仓库源码运行。** 本 fork 没有发布到 PyPI，也没有发布独立 EXE；按包名从 pip 下载得到的上游 Instaloader 不是这个版本。

## 快速开始：下载一个用户的帖子

在仓库根目录运行以下命令，创建或复用 `.venv/` 并安装依赖和 Camoucat 浏览器。从 Camoufox 升级也需要联网重新运行一次：

```sh
python run.py --setup
```

后续 `run.py` 会自动使用 `.venv/`，无需手动激活。如果想在当前终端激活它，PowerShell 用 `.\.venv\Scripts\Activate.ps1`，macOS 或 Linux 用 `source .venv/bin/activate`。Linux 还需运行 `python run.py --python -m playwright install-deps firefox` 安装系统依赖。

例如，用自己的账号下载 `nasa` 主页上可见的帖子，跳过头像：

```sh
python run.py --login YOUR_USERNAME --no-profile-pic --dirname-pattern ".download/{target}" nasa
```

把 `YOUR_USERNAME` 换成你的登录用户名，把 `nasa` 换成目标用户名（不带 `@`）。已有会话会自动复用。示例中的帖子保存在 `.download/nasa/`。

如果只想先试一条，把帖子链接 `https://www.instagram.com/p/SHORTCODE/` 中的 `SHORTCODE` 代入下面的命令，保留 `--` 和短码前的 `-`：

```sh
python run.py --login YOUR_USERNAME --dirname-pattern ".download/first-post" -- -SHORTCODE
```

## 关注、粉丝列表和扫描任务

```sh
python run.py --login YOUR_USERNAME --list-following > following.tsv
python run.py --login YOUR_USERNAME --list-followers PROFILE > followers.tsv
python run.py --config scan.toml --task following selected
```

前两条命令分别导出当前账号的关注列表和指定账号的粉丝列表，包含 ID、用户名和昵称，不下载内容。运行扫描任务前，把 [scan.example.toml](scan.example.toml) 复制为 `scan.toml`，填好登录账号、扫描栏目和目标。任务按命令行列出的顺序运行。

[命令行参数参考](docs/cli.md) · [配置扫描任务与使用限制](docs/usage.md) · [开发、测试与打包](docs/development.md)
