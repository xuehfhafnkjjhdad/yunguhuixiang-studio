# -*- coding: utf-8 -*-
"""音色清单同步：读 voices/manifest.json，幂等同步 TTS 预设与人物库。

新增音色：把参考音频放进 voices/，在 manifest.json 追加一条，然后运行
    .venv/Scripts/python.exe -m pipeline.setup_voices
只校验清单（不连服务）：
    .venv/Scripts/python.exe -m pipeline.setup_voices --check
"""
import argparse
import json
import os

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MANIFEST = os.path.join(ROOT, "voices", "manifest.json")
DEFAULT_BASE = "http://127.0.0.1:7860/api/v1"


def load_manifest(path: str = DEFAULT_MANIFEST) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    voices = data.get("voices") or []
    if not isinstance(voices, list) or not voices:
        raise ValueError("manifest.json 的 voices 不能为空")
    voice_dir = os.path.dirname(os.path.abspath(path))
    seen = set()
    for v in voices:
        name = str(v.get("name") or "").strip()
        if not name or name in seen:
            raise ValueError("音色名缺失或重复：" + name)
        seen.add(name)
        wav = os.path.join(voice_dir, str(v.get("file") or ""))
        if not os.path.isfile(wav):
            raise ValueError("参考音频不存在：" + wav)
        v["_wav"] = wav
    return data


def sync(manifest_path: str = DEFAULT_MANIFEST,
         base_url: str = DEFAULT_BASE) -> dict:
    """幂等同步 preset 与 character；返回统计。"""
    data = load_manifest(manifest_path)
    voices = data["voices"]
    # 探活并取已有列表
    try:
        presets = set(requests.get(base_url + "/presets", timeout=5).json()
                      ["presets"])
        chars = {c["name"] for c in requests.get(
            base_url + "/lf/characters", timeout=5).json()["items"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": "TTS 服务未启动或不可达：" + str(e),
                "checked": len(voices), "created_presets": 0,
                "created_characters": 0}

    created_p, created_c = 0, 0
    for v in voices:
        name = v["name"]
        if name in presets:
            print("preset 已存在，跳过：", name)
        else:
            with open(v["_wav"], "rb") as f:
                r = requests.post(
                    base_url + "/presets",
                    data={"name": name.encode("utf-8")},
                    files={"prompt_audio": (os.path.basename(v["_wav"]), f,
                                            "audio/wav")},
                    timeout=60)
            print(("OK preset " if r.ok else "FAIL preset ") + name,
                  r.status_code, r.text[:100])
            if r.ok:
                created_p += 1
                presets.add(name)

        if name in chars:
            print("character 已存在，跳过：", name)
        elif name not in presets:
            print("SKIP character：preset 缺失", name)
        else:
            traits = list(v.get("roles") or []) + list(v.get("emotions") or [])
            payload = {"name": name, "ref": name, "traits": traits}
            r = requests.post(
                base_url + "/lf/characters",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"}, timeout=30)
            print(("OK character " if r.ok else "FAIL character ") + name,
                  r.status_code, r.text[:100])
            if r.ok:
                created_c += 1
                chars.add(name)

    return {"ok": True, "checked": len(voices),
            "created_presets": created_p, "created_characters": created_c}


def main() -> None:
    ap = argparse.ArgumentParser(description="空谷回响 · 音色清单同步")
    ap.add_argument("--manifest", default=DEFAULT_MANIFEST)
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--check", action="store_true",
                    help="只校验清单与音频文件，不连接服务")
    a = ap.parse_args()
    if a.check:
        data = load_manifest(a.manifest)
        print("清单校验通过：%d 条音色" % len(data["voices"]))
        for v in data["voices"]:
            print("  - %s | %s | roles=%s | %s" % (
                v["name"], v["file"], ",".join(v.get("roles") or []),
                v.get("status", "ready")))
        return
    res = sync(a.manifest, a.base)
    print(json.dumps(res, ensure_ascii=False))
    if not res["ok"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
