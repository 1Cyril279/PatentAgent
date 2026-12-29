# Windows 安装版

适用于 Windows 10/11 x64，依赖系统自带的 .NET Framework 4.8。首次安装建议预留 2 GB 可用空间，更新前另留 2 GB。安装器为当前用户创建桌面和开始菜单快捷方式，无需安装 Python、Node.js 或 uv。当前生成的 EXE 未签名，分发前请确认来源。

## 下载与升级

从 [PatentAgent 4.0](https://github.com/1Cyril279/PatentAgent/releases/tag/V4.0.0) 下载 [Windows 安装包](https://github.com/1Cyril279/PatentAgent/releases/download/V4.0.0/PatentAgent-V4.0.0-win-x64.exe) 和 [校验清单](https://github.com/1Cyril279/PatentAgent/releases/download/V4.0.0/PatentAgent-V4.0.0.sha256)。在下载目录打开 PowerShell，执行以下命令。输出应为 `True`，否则请停止安装并核对文件。

```powershell
$file = "PatentAgent-V4.0.0-win-x64.exe"
$hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
(Get-Content -LiteralPath "PatentAgent-V4.0.0.sha256") -contains "$hash  $file"
```

从旧版升级时，先暂停订阅，切回工作台，退出服务并备份 `%LOCALAPPDATA%\PatentAgent\my_patents` 和 `%LOCALAPPDATA%\PatentAgent\.patentagent`。手动安装时双击已校验的 EXE。已有安装版也可在启动器检测到新版本后使用「一键更新并重启」。安装版不会自动导入源码版的数据。

## 使用与卸载

启动器将服务绑定到随机的本机回环端口。每次启动都会向 GitHub 请求最新稳定版信息。检查失败时可在启动窗口重试。升级会停止当前服务，请等待正在执行的任务完成，重启后使用新打开的标签页。启动失败时请查看 `%LOCALAPPDATA%\PatentAgent\desktop.log`。

退出启动器后，删除桌面和开始菜单的 PatentAgent 快捷方式，以及 `%LOCALAPPDATA%\PatentAgent` 中的 `app` 和 `updates` 子目录即可卸载。请保留 `my_patents` 和 `.patentagent`，后者可能含模型凭据。升级或迁移前请备份这两个目录。

## 构建和发布

在 Windows x64 的干净 Git 工作区根目录执行以下 PowerShell 命令。构建器打包专用虚拟环境中的所有依赖，请勿使用含有其他项目依赖的环境。

```powershell
uv sync --python 3.13 --managed-python --frozen --extra mcp --no-dev --no-install-project
npm --prefix frontend ci
npm --prefix frontend run build
.venv/Scripts/python.exe windows/build.py
```

发布前核对 Python、前端和锁文件中的项目版本。发布标签使用 `V主版本.次版本.修订号`。`V4.0.0` 的发布工作流从 `dist` 取出对应 EXE，解压到临时目录，以包内 Python 测试首页和健康接口，随后上传 `windows-installer` 构建产物。发布负责人核对同一提交的源码包和 macOS 安装包后，统一生成 SHA-256 清单并发布。详见[发布维护说明](../docs/development/reliability-and-release.md#ci-与发布)。

升级只接受 1Cyril279/PatentAgent 的最新正式发布中名称为 PatentAgent-V主版本.次版本.修订号-win-x64.exe 的资产。安装前比对 GitHub API 返回的资产地址、大小和 SHA-256 摘要。此机制依赖 GitHub 仓库和发布权限的安全性，不能代替发布者数字签名。
