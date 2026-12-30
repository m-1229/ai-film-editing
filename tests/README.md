# 测试

在仓库根目录激活项目虚拟环境，用模块名运行。离线检查无需下载视觉模型，也不会渲染成片。

```bash
python -m tests.check_editing
```

| 范围 | 命令 |
| --- | --- |
| 逐镜选材、时序与二剪逻辑 | `python -m unittest tests.test_sequence_evidence tests.test_vision_director` |
| 混剪编排 | `python -m tests.test_montage` |
| 对话导演 | `python -m tests.test_director` |
| 口播复核 | `python -m unittest tests.test_talking_head_review` |
| 转写缓存与繁简转换 | `python -m tests.test_subtitle_t2s` |

部分历史套件是独立脚本，直接运行 `unittest discover` 无法覆盖所有断言。需要验证真实渲染时，再单独运行端到端套件。`test_autocut_fx` 需要本地 `projects/test_rough.mp4`，`test_speech_e2e` 需要 `projects/test_demo.mp4`，两者都不会随仓库分发。
