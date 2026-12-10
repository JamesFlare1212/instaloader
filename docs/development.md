# 开发与打包

`python run.py --setup` 在仓库内创建 `.venv/`，从当前源码做 editable 安装，并按 Camoufox 库的版本安装配对的浏览器。下载时校验发布资产的 SHA-256。Python 依赖来自包索引，fork 本身不从索引下载。

用 `run.py` 启动工具：子进程的临时目录（包括 Firefox 临时 profile、Playwright 产物和媒体缓冲）、浏览器二进制、pip 与检查器缓存位于 `.work/`。关闭进程后可删除 `.work/` 和 `.venv/`，再运行 setup 重建。它们不是媒体归档；会话和 latest-stamps 默认仍保存在用户配置目录。直接用系统 Python 或运行第三方工具不继承这些路径。

```sh
python run.py --python -m unittest discover -s test -v
python run.py --python -m pip install -e ".[dev]"
python run.py --python -m pylint instaloader run.py
python run.py --python -m mypy instaloader run.py
```

测试使用离线数据和本机 HTTP 服务，不需要 Instagram 账号。

Pylint 只用 `.pylintrc` 列出的规则阻断 CI，不按分数、格式或复杂度指标阻断。格式、导入位置、内部接口和第三方私有 API 依赖由代码审查判断。确需豁免时限定到具体规则和代码行。

## 为什么移除旧 Windows EXE

旧流水线改写 CLI 源码、从文档站复制图标，再用 PyInstaller 单文件模式打包并上传 Release。它收集 Python 包的数据，但没有交付匹配的 Camoufox Firefox；EXE 能显示帮助，不代表在干净机器上能启动浏览器。本 fork 只维护源码运行，不生成或发布二进制。

若恢复分发，优先评估目录式便携包：分别处理 Python 运行时、Playwright 的 Node 驱动、配对的 Firefox 及各自许可证；把可写缓存与程序文件分开。在没有 Python、没有全局浏览器缓存的 Windows 上，解压后至少要通过本地页面访问、媒体下载和进程退出清理测试，再考虑发布。
