# OpenBot

OpenBot 是本地多 Agent 群聊工作台。成员在同一个房间讨论、派工，并在共享工作区交付文件。

## 启动

在 Windows 安装 Node.js 22.12 或更高版本和 uv。群聊与任务通过 PATH 中的 `opencode` 运行，请先在 OpenCode 中配置可用的 `deepseek/deepseek-v4-pro` 模型。

在项目目录打开 PowerShell，执行：

```powershell
.\start.ps1
```

脚本按锁文件安装依赖，构建 React 页面，再启动 FastAPI。打开 [OpenBot 工作台](http://127.0.0.1:8000)。

## 使用

首次打开时，填写 2–5 位成员的姓名和角色。首位成员是群主。发送群消息，或点击顶部成员名插入 @ 提及。Enter 发送，Shift+Enter 换行。

右侧 Tasks 显示派工人、执行人、进度和结果。Files 按项目列出产物，点击文件可在新标签页预览。页面每秒同步一次。

成员、消息和任务保存在 `group-data/group.db`，共享项目文件位于 `group-data/work/`。

## 验证

```powershell
npm.cmd run build
uv run --locked python -m unittest discover -s tests -v
```
