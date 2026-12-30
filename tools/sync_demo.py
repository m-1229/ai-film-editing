#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成 GitHub Pages 用的静态演示版（docs/）。

共用界面从 web/ 同步。演示接口、样式、示例素材和文档只保留在 docs/。

用法：
    python tools/sync_demo.py
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
OUT = ROOT / "docs"
SHARED = ("app.js", "style.css", "icon.ico", "icon.png", "dusk.svg")

REPO_URL = "https://github.com/m-1229/ai-film-editing"

BANNER = """
    <!-- 在线演示提示：由 tools/sync_demo.py 生成，勿手改 -->
    <div class="demo-badge">
      <b>在线演示</b>
      <span>使用示例素材体验操作，剪辑与导出为模拟结果</span>
      <a href="%s" target="_blank" rel="noopener">源码</a>
    </div>
""" % REPO_URL


def fail(msg):
    print("[错误] " + msg)
    raise SystemExit(1)


def main():
    if not (WEB / "index.html").exists():
        fail("找不到 web/index.html，请在项目根目录运行本脚本")
    for name in ("demo.js", "demo.css", "assets/sample.mp4"):
        if not (OUT / name).is_file():
            fail("缺少演示资源 docs/%s，请从版本库恢复" % name)

    for name in SHARED:
        if not (WEB / name).exists():
            fail("web/%s 不存在" % name)

    html = (WEB / "index.html").read_text("utf-8")

    # 1) 绝对路径改成相对路径，否则部署在 /ai-film-editing/ 子路径下会 404
    html = html.replace('href="/web/', 'href="./').replace('src="/web/', 'src="./')
    if "/web/" in html:
        fail("index.html 里还有 /web/ 绝对路径没替换掉")

    html = html.replace("导入视频", "载入示例视频").replace("选择视频", "载入示例")
    html = html.replace("导入素材，告诉 AI 你想怎么剪。", "用示例视频体验剪辑流程。").replace("MP4 · MOV · AVI · MKV · WebM", "无需上传本地文件")

    # 2) 标题标注演示版，避免和本地应用混淆
    old_title = "<title>视频工作台</title>"
    if old_title not in html:
        fail("index.html 的 <title> 结构变了，请检查")
    html = html.replace(old_title, "<title>视频工作台 · 在线演示</title>", 1)

    # 3) 先加载演示层，再加载 app.js，让 fetch 在任何请求发出前就被接管
    script_tag = '<script src="./app.js"></script>'
    if script_tag not in html:
        fail("index.html 里找不到 app.js 的引用")
    html = html.replace(
        script_tag, '<script src="./demo.js"></script>\n' + script_tag, 1
    )

    # 4) 演示样式放在 style.css 之后，确保能覆盖
    if "</head>" not in html:
        fail("index.html 结构异常：没有 </head>")
    html = html.replace(
        "</head>", '  <link rel="stylesheet" href="./demo.css" />\n</head>', 1
    )

    # 5) 在顶栏上方显示演示说明
    header_tag = '<header class="topbar">'
    if header_tag not in html:
        fail("index.html 里找不到顶栏")
    html = html.replace(header_tag, BANNER.lstrip() + "  " + header_tag, 1)

    for name in SHARED:
        shutil.copy2(WEB / name, OUT / name)
    (OUT / "index.html").write_text(html, encoding="utf-8", newline="\n")

    # 跳过 Jekyll 处理，静态文件原样发布
    (OUT / ".nojekyll").write_text("", encoding="utf-8")

    print("已同步 web/ 界面到 docs/，保留演示专用资源和开发文档。")


if __name__ == "__main__":
    main()
