# AGENTS.md

本仓库研究《Ace Combat Infinity》的文件系统和游戏资源格式。ACI File Tools 是位于 `Tools/ACI-File-Tools` 的 NiceGUI 应用。

## ACI File Tools 目录

- `app/main.py` 是程序入口，`app/main_window.py` 注册工具页面，`app/ui_common.py` 提供共用控件和后台任务。
- `app/` 下的归档模块负责 PAC、TSS 和 FHM 的解析、浏览、打包和差分。`app/aci_font_tools/`、`app/aci_text_tools/` 和 `app/aci_game_event_tools/` 分别维护字体、文本和活动数据处理。
- `app/tests/` 存放 `unittest` 测试。测试通过 `app.*` 导入被测模块，使用临时目录构造样本。
- `app/thirdparty/` 存放字体转换所用的 `texconv.exe` 和 DirectXTex 许可证。
- `run_gui.bat` 和 `run_with_console.bat` 位于工具根目录，通过 `app.main` 启动应用。
- `.venv/`、`input/`、`output/` 和 `config/` 位于工具根目录。游戏资源、打包产物及含本机绝对路径的配置留在本地。

## 安装、运行和测试

在 Windows PowerShell 中从仓库根目录执行以下命令。原生窗口使用 Microsoft Edge WebView2。

```powershell
Set-Location Tools/ACI-File-Tools
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run_gui.bat
```

在工具根目录运行以下命令，分别用于查看启动日志、启动本地浏览器界面和运行测试。

```powershell
.\run_with_console.bat
.\.venv\Scripts\python.exe -m app.main --browser
.\.venv\Scripts\python.exe -m unittest discover -s app/tests -t . -v
```

## 修改和验证

- PAC/TSS 浏览器与 Game Events 共用 FHM 根优先级。先比较 `DateRaw`，日期相同时比较来源优先级，优先级相同时取后注册的根。胜出的删除标记屏蔽同哈希的其他根。按完整根处理覆盖。
- PAC/TSS 打包按哈希取参考归档中最新的 FHM 日期加一天。没有带日期的匹配项时使用本地打包日期。紧凑 TSS 差分以完整 FHM 根为单位保留改动。
- 文件格式见 [PAC Format](Docs/PAC_Format.md)。TSS 挂载顺序、覆盖规则和 RPCS3 实测见 [Game Event Configuration](Docs/Game_Event_Configuration.md)。更新运行时结论时，记录游戏版本、测试条件，并区分 IDA 静态分析与 RPCS3 实测。
- 涉及 RPCS3 部署时保留原版 DATA 和 TSS，在隔离副本中验证。检查启动和菜单画面时使用窗口化运行。
- 在当前项目目录工作，可以创建本地提交。禁止推送到远端仓库。
