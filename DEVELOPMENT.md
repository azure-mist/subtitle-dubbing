# 开发与发布

## 代码入口

| 模块 | 职责 |
| --- | --- |
| app.py | 本机 HTTP 服务、字幕导入、编辑、音色和文件接口 |
| captions.py | 双语字幕解析、编码、时间码和重复区间处理 |
| grouping.py | Ollama 分批推理、分组校验、回退与增量匹配 |
| jobs.py | 单工作线程、暂停和恢复、片段复用、候选与整轨导出 |
| engine.py | IndexTTS 2.5 适配、音频有效性和时间轴调度 |
| workspace.py | 工作区路径、元数据持久化和清理 |
| web/ | 不依赖前端构建工具的本地页面 |

## 验证

在已准备好的工作台 Python 环境中运行。完整测试需要 FFmpeg 和 Windows 本机回环套接字，不需要下载权重。Node 只用于静态语法检查。共享 IndexTTS 环境沿用其官方 v2.5.0 的 uv.lock 与 webui 扩展，requirements.txt 记录工作台独立客户端直接依赖。

```powershell
python -m unittest discover -s tests -v
node --check web/app.js
git diff --check
```

本机开发可显式调用 `D:\AI\Envs\IndexTTS\main\Scripts\python.exe`。需要真实推理时，先将当前进程的 `DUBBING_WORKSPACE` 指向独立测试目录，`DUBBING_PORT` 设为空闲端口。不要在同一工作区同时运行两个工作台进程。

手工验收用两份字幕验证翻页与滚动位置，用跨条短句分别检查中文和英文。核对组编号、试听复用、WAV 采样率、偏移及 aligned.srt。再测试中断、恢复和清理。真实课程、参考音色、模型和机器日志均留在仓库外。

## 开发日志约定

1. 从 main 开功能分支。按功能或修复提交，提交说明写明影响范围。涉及数据布局时记录是否兼容旧任务。
2. 开发时在 [CHANGELOG.md](CHANGELOG.md) 的“未发布”段落按变更记录背景、用户可见效果、验证和限制。日常命令输出留在本地。
3. 发布前复查测试、工作树、待发布文件和版本号。将未发布条目归入带日期的版本，更新 README 和接口版本。保留旧条目供追溯。
4. 合并到 main 后以 `v主版本.次版本.修订号` 标记。发布后核对远端提交与标签。代码回退不恢复已清理的任务资料。

用 `git log --oneline --decorate` 查看提交历史，用 `git log -- CHANGELOG.md` 查阅开发日志变动。
