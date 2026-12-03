"""edge-ssml-synth.py — 按 JSON 规格合成一条语音（供 voice-edge-tts.mjs 调用）。

edge 朗读接口最多认 **2 个** `<prosody>`（第 3 个起 `NoAudioReceived`），所以规格有两种：

- 老形状（一处重读）：「前缀」「重读段」「后缀」三块 —— 前缀与重读段各一个 prosody，
  后缀按默认速度念；
- `segs`（两处重读，2026-12-04）：`[{"t": "…", "strong": true|false}, …]` —— 两段重读
  各一个 prosody，普通段**不带 prosody**（按默认速度），正好卡在两个额度内。

JSON 字段：
  { "plain": "整句（不带标记）",
    // 老形状：
    "pre":   "重读段前面的文本",
    "emph":  "重读段",
    "suf":   "重读段后面的文本",
    "preRate": "+10%", "preVolume": "+0%",
    // 新形状（有 segs 时优先）：
    "segs":  [{"t": "现在只开了", "strong": false}, {"t": "听觉", "strong": true}, …],
    "emphRate": "+0%", "emphVolume": "+15%", "emphPitch": "+15Hz",
    "voice": "zh-CN-XiaoxiaoNeural", "out": "…mp3" }

用法：python edge-ssml-synth.py --spec <spec.json>
"""
import argparse
import asyncio
import json

import edge_tts
import edge_tts.communicate as com


def build(spec: dict) -> str:
    esc = lambda x: x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    strong = (
        f"<prosody rate='{spec['emphRate']}' volume='{spec['emphVolume']}' "
        f"pitch='{spec['emphPitch']}'>"
    )
    parts = []
    segs = spec.get("segs")
    if segs:
        for seg in segs:
            text = esc(str(seg.get("t", "")))
            if not text:
                continue
            parts.append(f"{strong}{text}</prosody>" if seg.get("strong") else text)
    else:
        pre = esc(spec.get("pre", ""))
        emph = esc(spec.get("emph", ""))
        suf = esc(spec.get("suf", ""))
        if pre:
            parts.append(
                f"<prosody rate='{spec['preRate']}' volume='{spec['preVolume']}' pitch='+0Hz'>{pre}</prosody>"
            )
        parts.append(f"{strong}{emph}</prosody>")
        parts.append(suf)
    return (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='zh-CN'>"
        f"<voice name='{spec['voice']}'>{''.join(parts)}</voice></speak>"
    )


async def run(plain: str, ssml: str, voice: str, out: str) -> None:
    com.mkssml = lambda tc, escaped_text: ssml
    client = edge_tts.Communicate(plain, voice)
    with open(out, "wb") as fh:
        async for chunk in client.stream():
            if chunk["type"] == "audio":
                fh.write(chunk["data"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    a = ap.parse_args()
    spec = json.loads(open(a.spec, encoding="utf-8").read())
    ssml = build(spec)
    asyncio.run(run(spec["plain"], ssml, spec["voice"], spec["out"]))


if __name__ == "__main__":
    main()
