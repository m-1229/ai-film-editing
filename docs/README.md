# 开发文档与在线演示

| 想了解什么 | 入口 |
| --- | --- |
| 本轮改动与验证范围 | [连续动作与二剪复核](2026-12-30.md) |
| 上一轮实片记录 | [卡点混剪](2026-12-29.md) |
| 还要做什么 | [剪辑任务清单](剪辑任务清单.md) |
| 历史资料 | [进度交接](history/progress.md) · [最初规划](history/项目规划.md) |
| 本地验证 | [测试说明](../tests/README.md) |

## 维护 GitHub Pages

GitHub Pages 从 `main` 的 `/docs` 发布。[在线演示](https://m-1229.github.io/ai-film-editing/) 使用示例素材和模拟接口。

- 通用界面改 [web/](../web/)，在仓库根目录运行 `python tools/sync_demo.py`，提交同步后的页面、脚本、样式和图标。
- 演示专用的 [demo.js](demo.js)、[demo.css](demo.css) 与 [示例视频](assets/sample.mp4) 直接保存在本目录。同步脚本会校验并保留它们。
- `index.html` 由脚本插入演示提示及接口层。保留 `.nojekyll`，不要整目录清空重建。
