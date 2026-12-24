# EasyCCD · 128 点线阵 CCD 调试与采集

看实时波形、冻结调参、按场景录制原始帧，再用同一批数据比较滤波和阈值。**冻结预览不停止录制，停止录制不等于保存到磁盘。**

```powershell
# 在仓库根目录执行
uv sync
uv run src/main.py
```

1. 选择 COM 口和波特率，点击「连接」。没有帧时先确认下位机在发 `AA 55 80` 开头的 132 字节帧，而不是文本日志。
2. 「采集」填场景标签，例如 `初赛 / 3→5 / 门前 / 开灯`，设置单批容量，点击「录制原始帧」。容量满会覆盖最早的帧。
3. 点击「冻结预览」后切到「滤波」「阈值」调参，录制仍继续。结束后点击「导出全部暂存批次」写 CSV。只想导出某一批时选中它，在「文件 → 导出数据」操作。
4. 「文件 → 导入CSV」或选择暂存批次回放。进入回放将断开串口并暂存正在录制的数据。导出成功的批次会从暂存列表移除。

详见[采集与回放](docs/采集与回放.md)：采集口径、CSV 列、和小车联调、补光对照实验及限制。开发前读 [AGENTS.md](AGENTS.md)。

## 版本边界

- `8d6a26f`：改造前的历史版本，导出的像素可能已滤波。
- 原始录制与实时预览分开，支持冻结、场景标签和覆盖计数。

查看改动：`git log --oneline --reverse 8d6a26f..HEAD`。

## 离线验证

```powershell
$env:QT_QPA_PLATFORM='offscreen'
uv run python -m unittest discover -s tests -v
uv run python -m compileall src tests
uv run python tests/bench_preview.py   # 只测离线绘制，比较 HEX 满 300 行前后
Remove-Item Env:QT_QPA_PLATFORM   # 恢复正常桌面显示
```

当前测试不需要真实串口。热插拔、实际吞吐、长时间采集和下位机对控制周期的影响仍需实测。
