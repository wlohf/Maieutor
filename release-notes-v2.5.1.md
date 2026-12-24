# 启问 Maieutor v2.5.1

发布时间：2026-12-24 · 官网：[https://maieutor.com](https://maieutor.com)

> **不替你学，教你会学。** — 开源、可自部署的 AI 学习教练（原名 Mnemox）。

## 本次重点修复与体验升级

### 1. 修复 Windows 首次启动崩溃（`TypeError: fetch failed`）
- **根因修复**：为后端启动时加载的 `coach_redline_rules.json` 与 `coach_persona_presets.json` 补齐显式 `encoding="utf-8"`，并在桌面端启动后端子进程时注入 `PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8`，彻底解决中文 Windows 默认 GBK / 英文 Windows 默认 `cp1252` 下后端导入阶段崩溃退出的问题。
- **启动快速失败与日志诊断**：健康检查现会实时监听本地后端进程提前退出，不再干等 45 秒只弹 `fetch failed`，而是立刻展示退出码、`backend.log` 路径与最近报错日志。
- **CI 真机启动门禁**：Windows 发布流水线在静默安装后新增不带 `PYTHONUTF8` 拉起 `mnemox-backend.exe` 并验证 `GET /health` 返回 200 的冒烟检查，杜绝同类问题回归。

### 2. 原生桌面外观打磨（全新 Maieutor 图标 + 移除默认菜单栏）
- **全套 Maieutor 新图标**：基于官网书页火花标志生成多分辨率 Windows 图标（`icon.ico`）、主窗口任务栏图标与托盘图标，并将托盘提示与菜单文案统一为 `Maieutor`（保持老用户 `%APPDATA%\Mnemox` 本地数据目录无缝兼容）。
- **去掉 Electron 默认菜单栏**：移除 Windows / Linux 窗口顶部 `File / Edit / View / Window / Help` 浏览器菜单条（按 `Alt` 也不会误弹出），视觉更贴近正式原生桌面软件。

### 3. 自动更新体验升级 & 消除左下角 502 报错弹窗
- **右下角一键更新提示卡**：桌面端静默检测到新版本后，在右下角弹出液态玻璃更新提示卡，点击 **「一键更新」** 即可显示实时下载进度条与下载速度，下载完成后自动停止本地服务并重启软件安装。
- **修复登录后左下角 `502` 报错**：后台自动检查更新改为静默模式，网络受限时不再弹出红色错误条；同时桌面本地模式放行系统/环境变量代理，提升国内网络下访问更新源的成功率。

### 4. 全新 6 步聚光灯新手功能导览（支持随时「跳过引导」）
- 首次登录自动弹出 6 步聚光灯交互导览，依次高亮并讲解 **「今天」驾驶舱 → 「资料」静默蒸馏与 `SKILL.md` → 「学习」互动卡片与学习 DNA → 「复习」48h 独立复测与长期记忆 → 左下角「设置」一键配模型 / 示例体验**。
- 每一步右上角均提供 **「跳过引导」** 按钮（也支持 `Esc` 跳过与方向键翻页），之后随时可从左下角头像菜单 **「功能导览」** 重新观看；同步优化了桌面端 AI 连接提示文案。

---

## Windows 桌面端安装说明

1. 下载下方资产中的 **`Maieutor-Setup-2.5.1.exe`**，双击即可一键安装或覆盖升级（保留原有本地学习数据，新电脑安装默认为空白本地库）。
2. 已安装旧版本的桌面端在联网后也可通过右下角更新提示卡一键更新，或到 **「设置 → 系统与更新」** 检查安装。
3. **关于 Windows SmartScreen 提示**：本开源版本暂未购买商业 Authenticode 代码签名证书，首次运行若系统弹出「Windows 已保护你的电脑」，可先对照 `SHA256SUMS.txt` 校验文件哈希，确认一致后点击「更多信息 → 仍要运行」。

## Docker 自部署（预构建镜像）

本标签同步触发 GHCR 预构建镜像发布，自部署用户可直接拉取运行：

```bash
git clone https://github.com/wlohf/Maieutor.git && cd Maieutor
python3 scripts/init_local_env.py
docker compose -f docker-compose.yml -f docker-compose.prebuilt.yml -f docker-compose.local.yml up -d --no-build
```

## 发布资产

- Windows 安装包：`Maieutor-Setup-2.5.1.exe`
- 自动更新清单：`latest.yml`
- 差分更新文件：`Maieutor-Setup-2.5.1.exe.blockmap`
- 校验清单：`SHA256SUMS.txt`
