# -*- coding: utf-8 -*-
"""中文繁转简规范化测试 —— 覆盖单句、混合、空值、长视频中段漂移全链路与结构不变性"""

import json
import sys
import tempfile
from pathlib import Path

from backend import subtitle as st

OK = 0
FAIL = []


def check(name, cond, detail=""):
    global OK
    if cond:
        OK += 1
        print(f"  ✓ {name}")
    else:
        FAIL.append(name)
        print(f"  ✗ {name}   {detail}")


def main():
    print("== A. 常见繁体转简体 ==")
    s = st._to_simplified("今天我們來測試這個功能")
    check("基本繁转简", s == "今天我们来测试这个功能", s)

    s2 = st._to_simplified("永遠優先，暗藏風險，端午從來不是")
    check("真实口播复现句繁转简", s2 == "永远优先，暗藏风险，端午从来不是", s2)

    print("\n== B. 简体保持稳定 ==")
    orig = "今天我们来测试这个功能，普通人口播字幕。"
    check("简体幂等不变", st._to_simplified(orig) == orig, st._to_simplified(orig))

    print("\n== C. 混合文本（英文/数字/符号/空格保留） ==")
    mixed = "AI 剪輯 v2.5：測試 100% 通過，FPS=29.97，Hello World!"
    exp_mixed = "AI 剪辑 v2.5：测试 100% 通过，FPS=29.97，Hello World!"
    check("混合文本仅转繁体字", st._to_simplified(mixed) == exp_mixed, st._to_simplified(mixed))

    print("\n== D. 空字符串 / None / 非中文 / 未覆盖字符 ==")
    check("空字符串", st._to_simplified("") == "")
    check("None 透传", st._to_simplified(None) is None)
    en = "Hello, this is an English subtitle 123.45!"
    check("纯英文不变", st._to_simplified(en) == en)
    jp_emoji = "こんにちは 🎬 🔥 𪚥"
    check("日文假名/emoji/未覆盖生僻字不变", st._to_simplified(jp_emoji) == jp_emoji, st._to_simplified(jp_emoji))

    print("\n== E. 长视频中段漂移全链路（转写分段 -> 断句 -> 词对齐 -> 映射 -> SRT/ASS） ==")
    # 模拟 10 段：前 20% 简体、中 40% 繁体、后 40% 混合
    raw_segs = [
        {"start": 0.0, "end": 2.0, "text": "大家好，欢迎来到今天的分享。",
         "words": [{"start": 0.0, "end": 0.8, "text": "大家好"}, {"start": 0.9, "end": 2.0, "text": "欢迎来到今天的分享。"}]},
        {"start": 2.1, "end": 4.0, "text": "我们先看第一个重点。",
         "words": [{"start": 2.1, "end": 3.0, "text": "我们先看"}, {"start": 3.0, "end": 4.0, "text": "第一个重点。"}]},
        {"start": 4.2, "end": 6.5, "text": "這是一個長視頻中段漂移測試。",
         "words": [{"start": 4.2, "end": 5.2, "text": "這是一個"}, {"start": 5.2, "end": 6.5, "text": "長視頻中段漂移測試。"}]},
        {"start": 6.6, "end": 9.0, "text": "永遠優先守住本金，遠離風險。",
         "words": [{"start": 6.6, "end": 7.8, "text": "永遠優先守住本金"}, {"start": 7.8, "end": 9.0, "text": "遠離風險。"}]},
        {"start": 9.2, "end": 11.5, "text": "簡簡單單就滿心歡喜。",
         "words": [{"start": 9.2, "end": 10.3, "text": "簡簡單單"}, {"start": 10.3, "end": 11.5, "text": "就滿心歡喜。"}]},
        {"start": 11.6, "end": 14.0, "text": "別讓口頭禪影響整體節奏。",
         "words": [{"start": 11.6, "end": 12.8, "text": "別讓口頭禪"}, {"start": 12.8, "end": 14.0, "text": "影響整體節奏。"}]},
        {"start": 14.2, "end": 16.5, "text": "最後 AI 會導出 1080p 成片。",
         "words": [{"start": 14.2, "end": 15.3, "text": "最後 AI 會導出"}, {"start": 15.3, "end": 16.5, "text": "1080p 成片。"}]},
        {"start": 16.6, "end": 19.0, "text": "支持 SRT 和 ASS 雙格式。",
         "words": [{"start": 16.6, "end": 17.8, "text": "支持 SRT 和 ASS"}, {"start": 17.8, "end": 19.0, "text": "雙格式。"}]},
        {"start": 19.2, "end": 21.0, "text": "記得點讚關注，下期再見。",
         "words": [{"start": 19.2, "end": 20.1, "text": "記得點讚關注"}, {"start": 20.1, "end": 21.0, "text": "下期再見。"}]},
        {"start": 21.2, "end": 23.0, "text": "谢谢大家观看！",
         "words": [{"start": 21.2, "end": 23.0, "text": "谢谢大家观看！"}]},
    ]

    with tempfile.TemporaryDirectory() as td:
        cp = Path(td) / "asr_cache.json"
        payload = {"segments": raw_segs, "word_level": True, "language": "zh", "empty": False}
        cp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        loaded = st._read_cache([cp], need_words=True)
        check("缓存读取命中 10 条", loaded is not None and len(loaded) == 10, len(loaded or []))
        check("缓存原文件未被不可逆改写", "這是一個長視頻中段漂移測試" in cp.read_text(encoding="utf-8"))
        check("内存段保留 raw_text", loaded[2].get("raw_text") == "這是一個長視頻中段漂移測試。", loaded[2])

        cues = st.cues_from_transcription(loaded, max_chars=18, with_words=True)
        check("断句条数等于 10", len(cues) == 10, len(cues))
        check("词级时间全部对齐", all(c.get("words") for c in cues))

        # 逐条比对时间戳和顺序不变
        times_ok = all(
            abs(cues[i]["start"] - raw_segs[i]["start"]) < 0.01
            and abs(cues[i]["end"] - raw_segs[i]["end"]) < 0.5
            for i in range(len(raw_segs))
        )
        check("起止时间与顺序保持一致", times_ok)

        # 验证全部输出简体（无测试中的繁体字残留）
        trad_chars = set("這長視頻遠風險簡歡別讓頭禪體節後導雙記點讚關見")
        all_cue_text = "".join(c["text"] for c in cues)
        leaked = [ch for ch in all_cue_text if ch in trad_chars]
        check("全片 cues 无繁体残留", not leaked, leaked)

        mapped = st.map_cues(cues, [(0.0, 23.5)])
        check("map_cues 条数不变", len(mapped) == 10, len(mapped))

        srt_out = st.to_srt(mapped)
        check("to_srt 输出无繁体残留", not any(ch in srt_out for ch in trad_chars))

        ass_out = st.build_ass(mapped, 1080, 1920, style={"highlight": True})
        check("build_ass 输出无繁体残留", not any(ch in ass_out for ch in trad_chars))
        check("build_ass 保留 10 条 Dialogue", ass_out.count("Dialogue:") == 10, ass_out.count("Dialogue:"))

    print("\n== F. 旧缓存兼容：缺少/空 language 不执行繁转简 ==")
    base_segs = [
        {"start": 0.0, "end": 2.5, "text": "這是一段舊快取測試。",
         "words": [{"start": 0.0, "end": 1.0, "text": "這是一段"},
                   {"start": 1.0, "end": 2.5, "text": "舊快取測試。"}]},
        {"start": 2.6, "end": 5.0, "text": "永遠優先，暗藏風險。",
         "words": [{"start": 2.6, "end": 3.8, "text": "永遠優先，"},
                   {"start": 3.8, "end": 5.0, "text": "暗藏風險。"}]},
    ]

    def write_cache(td, payload):
        cp = Path(td) / "asr_cache.json"
        cp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return cp

    with tempfile.TemporaryDirectory() as td:
        payload = {"segments": base_segs, "word_level": True, "empty": False}
        cp = write_cache(td, payload)
        before = cp.read_text(encoding="utf-8")
        loaded = st._read_cache([cp], need_words=True)
        check("F1 旧缓存缺 language 字段保持繁体原样",
              loaded is not None and [x["text"] for x in loaded] == [x["text"] for x in base_segs],
              [x["text"] for x in (loaded or [])])
        check("F2 旧缓存缺 language 字段结构与词级时间戳不变",
              loaded is not None and loaded == base_segs, loaded)
        after = cp.read_text(encoding="utf-8")
        check("F3 读取后未改写旧缓存文件（未补写 language）",
              after == before and "language" not in json.loads(after), after[:120])

    for label, marker in [("F4 语言为空字符串", ""), ("F5 语言为 None", None),
                          ("F6 语言为纯空白", "   ")]:
        with tempfile.TemporaryDirectory() as td:
            payload = {"segments": base_segs, "word_level": True,
                       "language": marker, "empty": False}
            cp = write_cache(td, payload)
            loaded = st._read_cache([cp], need_words=True)
            check(f"{label} 保持繁体原样",
                  loaded is not None and [x["text"] for x in loaded] == [x["text"] for x in base_segs],
                  [x["text"] for x in (loaded or [])])

    print("\n== G. 明确标记非中文缓存：不执行繁转简 ==")
    for lang in ("en", "ja"):
        with tempfile.TemporaryDirectory() as td:
            payload = {"segments": base_segs, "word_level": True,
                       "language": lang, "empty": False}
            cp = write_cache(td, payload)
            before = cp.read_text(encoding="utf-8")
            loaded = st._read_cache([cp], need_words=True)
            check(f"G1-{lang} 非中文缓存原样返回且结构不变",
                  loaded == base_segs, [x["text"] for x in (loaded or [])])
            check(f"G2-{lang} 非中文缓存磁盘文件不变",
                  cp.read_text(encoding="utf-8") == before)

    print("\n== H. 明确标记中文缓存：正常繁转简且保留结构 ==")
    for lang in ("zh", "zh-CN", " ZH "):
        with tempfile.TemporaryDirectory() as td:
            payload = {"segments": base_segs, "word_level": True,
                       "language": lang, "empty": False}
            cp = write_cache(td, payload)
            before = cp.read_text(encoding="utf-8")
            loaded = st._read_cache([cp], need_words=True)
            check(f"H1-{lang!r} 中文缓存转简体",
                  loaded is not None
                  and [x["text"] for x in loaded] == ["这是一段旧快取测试。", "永远优先，暗藏风险。"],
                  [x["text"] for x in (loaded or [])])
            check(f"H2-{lang!r} 保留 raw_text、时间戳与顺序",
                  loaded is not None
                  and [x.get("raw_text") for x in loaded] == [x["text"] for x in base_segs]
                  and [x["start"] for x in loaded] == [x["start"] for x in base_segs]
                  and [x["end"] for x in loaded] == [x["end"] for x in base_segs],
                  loaded)
            check(f"H3-{lang!r} 词级 words 同步转简体并保留时间戳",
                  loaded is not None
                  and [w["text"] for w in loaded[0]["words"]] == ["这是一段", "旧快取测试。"]
                  and [w["start"] for w in loaded[0]["words"]]
                  == [w["start"] for w in base_segs[0]["words"]],
                  (loaded or [{}])[0].get("words"))
            check(f"H4-{lang!r} 中文缓存磁盘文件不被改写",
                  cp.read_text(encoding="utf-8") == before)

    print(f"\n结果: {OK} 通过, {len(FAIL)} 失败")
    if FAIL:
        print("失败项:", FAIL)
        sys.exit(1)


if __name__ == "__main__":
    main()
