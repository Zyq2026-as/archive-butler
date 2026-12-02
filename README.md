# 归档管家 ArchiveButler

一个面向 Windows 的软件归档与目录迁移工具：把不常用的大软件搬到其他磁盘，在原位置留下 NTFS Junction（目录联接），再通过校验和回滚保证可恢复。

> **重要安全说明**：本项目会移动真实目录并创建/删除联接。请先备份重要数据，并先在虚拟机或非关键目录测试。不要对 Windows 系统目录、正在运行的程序目录直接操作。

## 功能

- 扫描已安装软件，按体积和闲置天数给出归档建议
- 归档到指定归档库，原位置保留 Junction，快捷方式和注册表路径继续可用
- 复制后校验文件数量、总大小和抽样 SHA-256
- 全流程失败回滚
- 还原归档，支持保留或清理归档库副本
- 归档记录 SQLite 数据库，可自检链接与目标目录
- 可选的云盘中心与安卓 USB 备份（实验性功能，需要自行准备外部 CLI/ADB）

## 系统要求

- Windows 10/11
- Python 3.10+
- 可选：7-Zip（压缩归档时需要）
- 可选：`aliyunpan`、`BaiduPCS-Go`、`cloud189-safe`、`adb`（仅云盘/安卓功能需要）

## 快速开始

```powershell
git clone https://github.com/Zyq2026-as/archive-butler.git
cd archive-butler
python -m pip install -r requirements.txt
copy config.example.json 配置.json
python 归档管家.pyw
```

第一次使用建议：

1. 打开“设置”，确认“归档库目录”和“扫描根目录”。
2. 先选择一个**不重要的小软件**做测试。
3. 确认归档、还原、自检都正常后，再处理大软件。

## 配置

程序默认把配置保存在项目目录下的 `配置.json`，记录保存在 `归档记录.db`。这两个文件都已被 `.gitignore` 排除，不要提交。

默认归档目录是当前用户主目录下的 `SoftwareArchive`；可以在设置中心或 `配置.json` 中改成其他磁盘。

## 打包

项目不附带签名证书，也不提交打包产物。可以使用 PyInstaller：

```powershell
python -m pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed --name 归档管家 归档管家.pyw
```

## 已知限制

- 只支持 Windows 的 NTFS Junction；跨文件系统或非 NTFS 目标可能失败。
- 某些带 DRM、反作弊、自动更新校验的软件不适合搬迁。
- 云盘接口和安卓备份属于实验性能力，第三方 CLI/接口变化可能导致不可用。
- 本项目不做自动删除；所有移动操作都应经过用户确认。

## 参与贡献

欢迎提交 Issue 和 Pull Request。提交前请：

- 不上传 `配置.json`、`归档记录.db`、账号配置、二维码、日志和任何本机路径。
- 不提交 `*.exe`、`发布/`、`更新/`、`备份/`、`环境/`。
- 对涉及删除、移动、Junction 的改动，先说明回滚方案。

## License

MIT License，详见 [LICENSE](LICENSE)。
